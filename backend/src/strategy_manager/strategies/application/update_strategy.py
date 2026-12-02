"""``UpdateStrategy``: changing a registered strategy, and the one change it
refuses to make.

**A strategy cannot be moved between capital pools.** ``venue`` and
``settlement_currency`` are fixed at registration and there is no way to edit
them here. That is not an omission — it is the guard.

Moving a strategy from one pool to another looks like an edit and is not. It
is a different pool of money, with a different balance, different minimums,
and — the part that costs — different open positions. A strategy holding a
long on spot that is switched to ``usdt-m`` would have its NEXT close routed
to the futures adapter: the close never reaches the position, the spot holding
stays open, and the system believes it closed. That is the same failure the
venue registry was built to prevent, arriving through the front door.

Checking "is a position open?" before allowing the move would be the obvious
alternative, and it is worse than it looks: the answer changes between the
check and the write, and a strategy that is flat right now may be mid-signal.
Refusing outright costs the owner one re-registration and removes the failure
entirely.

So: to trade the same idea on a different pool, register a second strategy.
Its id is the alert's ``signalType``, so this also forces the honest
conversation — you need a second alert, because one alert cannot mean two
different pools.

Everything that does NOT change where the money comes from is editable:
``name``, ``fill_mode``, ``enabled``, ``visibility``, ``description`` and the author's
note of when their TradingView alert expires (``tv_alert_expires_on``).

**The share is not editable here any more** (multi-user C.4b). It is each
subscriber's, changed through ``ChangeShare``. The strategy's own copy is written
once, at registration, and ``process_signal`` keeps sizing from it until C.6.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from uuid import UUID

from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.errors import DomainError
from strategy_manager.shared.domain.leverage import max_leverage
from strategy_manager.strategies.application.ports import (
    AuthorHasNoDisplayName,
    AuthorNamesPort,
    CommitPort,
    EnablementLogPort,
    PlanDoorPort,
    PoolLockPort,
    StrategyExposure,
    StrategyExposurePort,
    StrategyRepositoryPort,
    StrategySubscribersPort,
    SubscriberPool,
)
from strategy_manager.strategies.application.subscriber_locks import SubscriberLocks
from strategy_manager.strategies.domain.share_token import new_share_token
from strategy_manager.strategies.domain.stop_loss import StopLossPct
from strategy_manager.strategies.domain.strategy import (
    NEEDS_A_NAMED_AUTHOR,
    FillMode,
    Strategy,
    Visibility,
)

logger = logging.getLogger(__name__)


class Unchanged:
    """Says "leave it as it is" for a field whose None means something."""

    def __repr__(self) -> str:
        return "UNCHANGED"


UNCHANGED = Unchanged()


class UnknownStrategy(DomainError):
    """No strategy is registered under this id."""


class StrategyArchived(DomainError):
    """Archive is terminal (decision 14): once a strategy is archived, no
    PATCH and no allowed-pairs PUT may change it -- the ``terminal_at``
    precedent (design.md § 8, "Archived strategies are read-only"). This is
    stricter than merely refusing to re-enable one: EVERY field is frozen,
    so a client cannot rename or re-scope a retired strategy either."""


class PlanLimitReached(DomainError):
    """The author already has as many active strategies as their plan allows
    (paid-plans S3): turning one more on is refused. Disabling is never refused."""


class OpenPosition(DomainError):
    """The strategy still holds exposure on its pool: a non-zero ledger net
    on some allocation, a live reservation, or a SUBMITTED execution
    attempt (see ``StrategyExposure``'s own docstring for exactly what is
    checked). Archiving or disabling it now would make every future signal for
    it refused (decision 11) while the position it opened could never be closed
    again -- exactly what decision 14 exists to prevent.

    It lives here, next to ``UpdateStrategy``, because both ``ArchiveStrategy``
    and a disable raise it and ``archive_strategy`` already imports this module.

    ``exposure`` carries the same detail the 409 response names: symbols,
    allocations, live reservations and in-flight attempts.
    """

    def __init__(self, message: str, exposure: StrategyExposure) -> None:
        super().__init__(message)
        self.exposure = exposure


async def refuse_if_exposed(
    *,
    exposure_port: StrategyExposurePort,
    subscribers_port: StrategySubscribersPort,
    strategy: Strategy,
    pool: tuple[str, str, str],
    subscribers: Sequence[SubscriberPool],
    action: str,
    log: logging.Logger,
) -> None:
    """Raises ``OpenPosition`` when anyone still holds exposure on ``strategy``.

    The one reading and the one refusal archive and disable share, so the two can
    never answer differently. The caller holds every subscriber's pool lock and the
    row lock; the read is meaningless without them. ``log`` is the caller's logger,
    so each refusal is still logged under the use case that refused it."""
    exposure = await exposure_port.exposure(strategy.id, pool)
    if exposure.is_empty():
        return
    holders = holder_names(
        await subscribers_port.holders(strategy.id, subscribers), strategy.author_id
    )
    log.warning(
        "strategy %s refused, it still holds exposure: id=%s name=%r held_by=%s",
        action,
        strategy.id,
        strategy.name,
        holders,
    )
    raise OpenPosition(
        f"strategy {strategy.id} ({strategy.name!r}) still holds exposure "
        f"on {pool}: symbols={sorted(exposure.symbols)}, "
        f"allocations={[str(a) for a in exposure.allocations]}, "
        f"live_reservations={[str(r) for r in exposure.live_reservations]}, "
        f"in_flight_attempts={[str(a) for a in exposure.in_flight_attempts]}, "
        f"held_by={holders}",
        exposure,
    )


def holder_names(holders: list[UUID], author_id: UUID) -> list[str]:
    """Who still holds exposure, for the refusal and its log: the author as
    ``author``, anyone else by the first eight characters of their id and never by
    e-mail. An empty list means exposure no live subscriber holds: it belongs to a
    subscription that has ended."""
    return [
        "author" if holder == author_id else f"user {str(holder)[:8]}"
        for holder in sorted(holders, key=str)
    ]


@dataclass(frozen=True, slots=True)
class UpdateCommand:
    """Every field except ``strategy_id`` is optional. ``None`` means "leave
    it as it is", so a caller changing one thing cannot silently reset the
    rest to defaults it never sent.
    """

    strategy_id: UUID
    name: str | None = None
    fill_mode: FillMode | None = None
    enabled: bool | None = None
    visibility: Visibility | None = None
    # The one field that can be emptied, so "leave it" is ``UNCHANGED`` and None
    # clears it. Otherwise in its stored shape (``description_of``).
    description: str | None | Unchanged = UNCHANGED
    # Like the description: ``UNCHANGED`` leaves it, None clears it, a date sets it. Any
    # calendar date is accepted, past included (MT.1).
    tv_alert_expires_on: date | None | Unchanged = UNCHANGED
    # Applies to openings made after the change only (D5).
    stop_loss_pct: StopLossPct | None = None


class UpdateStrategy:
    """Edits the mutable half of a registered strategy.

    ``enablement_log``/``clock`` exist because ``enabled`` is not an
    ordinary field: every ACTUAL change to it must append exactly one event
    to the append-only enablement log, in the SAME transaction as the write
    (spec: strategy-lifecycle § "Enable/Disable Event Log"). Reading the
    strategy row through ``get_by_id_for_update`` (a ``SELECT ... FOR
    UPDATE``) rather than ``get_by_id`` is what makes "the same transaction"
    also mean "serialized against a concurrent toggle of the same row" —
    design.md § 9, tasks.md 2d.3.
    """

    def __init__(
        self,
        repository: StrategyRepositoryPort,
        commit: CommitPort,
        enablement_log: EnablementLogPort,
        clock: ClockPort,
        author_names: AuthorNamesPort,
        pool_lock: PoolLockPort,
        subscribers: StrategySubscribersPort,
        exposure: StrategyExposurePort,
        plan_door: PlanDoorPort,
    ) -> None:
        self._plan_door = plan_door
        self._repository = repository
        self._commit = commit
        self._enablement_log = enablement_log
        self._clock = clock
        self._author_names = author_names
        self._locks = SubscriberLocks(subscribers, pool_lock)
        self._subscribers = subscribers
        self._exposure = exposure

    async def update(self, command: UpdateCommand) -> Strategy:
        # A request that turns the strategy OFF takes archive's path: every
        # subscriber's pool lock first, the row lock second (the order archive's
        # docstring proves against a reachable deadlock), then the exposure read.
        # Any other update keeps the row lock alone. ``enabled=False`` is judged
        # from the request, not from an unlocked read of the row: a read taken
        # before the locks could be stale, and a disable that missed its locks
        # would be the race this guard exists to close.
        #
        # A request that NAMES a stop takes the same locks (RD.9a): whether it lowers
        # the cap is only known under the row lock, and a stop that lowers it lowers
        # the subscribers' seats in the same transaction, which is a write to every
        # subscriber's pool. It is judged from the request for the same reason.
        #
        # A request that turns the strategy ON also takes the author's user row
        # ``FOR UPDATE`` (paid-plans PP.3b): the plan's limit is counted under it, so two
        # enables at the limit cannot both pass. It comes after any pool lock and BEFORE
        # the strategy row, as ``SuspendAccount`` orders them. Like the disable, it is
        # judged from the request: ``enabled=True`` on an enabled strategy locks and
        # counts nothing it would refuse.
        disabling = command.enabled is False
        enabling = command.enabled is True
        locking = disabling or command.stop_loss_pct is not None
        locked: frozenset[int] = frozenset()
        subscribers: list[SubscriberPool] = []
        pool: tuple[str, str, str] | None = None
        if locking or enabling:
            unlocked = await self._repository.get_by_id(command.strategy_id)
            if unlocked is None:
                raise UnknownStrategy(f"no strategy registered under id {command.strategy_id}")
            if locking:
                # A strategy's pool is immutable (see this module's docstring).
                pool = (
                    unlocked.policy.exchange.value,
                    unlocked.policy.venue.value,
                    unlocked.policy.settlement_currency.value,
                )
                locked = await self._locks.acquire(command.strategy_id)
            if enabling:
                await self._plan_door.lock_user(unlocked.author_id)

        strategy = await self._repository.get_by_id_for_update(command.strategy_id)
        if strategy is None:
            raise UnknownStrategy(
                f"no strategy registered under id {command.strategy_id}"
            )
        if strategy.archived_at is not None:
            raise StrategyArchived(
                f"strategy {command.strategy_id} ({strategy.name!r}) is archived "
                "and read-only; nothing about it may be edited"
            )
        if pool is not None:
            # The subscribers again, under the row lock: one who joined after the
            # read has a pool no lock covers (``SubscriberLocks``).
            subscribers = await self._locks.confirm(
                command.strategy_id, locked, action="disable" if disabling else "update"
            )
            if disabling and strategy.enabled:
                await refuse_if_exposed(
                    exposure_port=self._exposure,
                    subscribers_port=self._subscribers,
                    strategy=strategy,
                    pool=pool,
                    subscribers=subscribers,
                    action="disable",
                    log=logger,
                )

        if enabling and not strategy.enabled:
            limit = await self._plan_door.strategies_at_limit(strategy.author_id)
            if limit is not None:
                logger.warning(
                    "strategy enable refused, plan limit reached: strategy=%s author=%s limit=%d",
                    strategy.id,
                    strategy.author_id,
                    limit,
                )
                raise PlanLimitReached(
                    f"your plan allows {limit} active strategies and you have {limit}; "
                    "disable one, or move to a plan with room, to turn this one on"
                )

        # On turning public or LINK, not on being so: a strategy made public before
        # names existed stays editable (decisions 27 and 41).
        turns_named = (
            command.visibility in NEEDS_A_NAMED_AUTHOR
            and command.visibility is not strategy.visibility
        )
        if turns_named and not await self._author_names.has_display_name(strategy.author_id):
            raise AuthorHasNoDisplayName

        policy = strategy.policy
        if command.fill_mode is not None:
            policy = replace(policy, fill_mode=command.fill_mode)

        updated = replace(
            strategy,
            name=strategy.name if command.name is None else command.name,
            policy=policy,
            enabled=strategy.enabled if command.enabled is None else command.enabled,
            stop_loss_pct=(
                strategy.stop_loss_pct if command.stop_loss_pct is None else command.stop_loss_pct
            ),
            description=(
                strategy.description
                if isinstance(command.description, Unchanged)
                else command.description
            ),
            tv_alert_expires_on=(
                strategy.tv_alert_expires_on
                if isinstance(command.tv_alert_expires_on, Unchanged)
                else command.tv_alert_expires_on
            ),
        )
        # Through ``with_visibility``, so the link's token is made, kept or dropped
        # with the change (decision 41).
        if command.visibility is not None:
            updated = updated.with_visibility(command.visibility, new_share_token)

        # A stop that lowers the cap lowers the seats above it, in this transaction
        # and under the locks taken above. Only a LOWERED cap does: a narrowed stop
        # raises it and an equal one leaves it, and neither touches a seat. An open
        # position keeps the leverage it opened with (the venue holds it); only the
        # next opening reads the seat.
        seats_lowered = 0
        if (
            pool is not None
            and updated.stop_loss_pct != strategy.stop_loss_pct
            and max_leverage(updated.stop_loss_pct.value)
            < max_leverage(strategy.stop_loss_pct.value)
        ):
            seats_lowered = await self._subscribers.lower_above(
                strategy.id, max_leverage(updated.stop_loss_pct.value), self._clock.now()
            )

        await self._repository.update(updated)

        # Only an ACTUAL change writes an event (spec: "A PATCH that does
        # not change the effective enabled value MUST write no event").
        # This append happens BEFORE commit, in the same session/
        # transaction as the row write above — if it raises, neither
        # persists (tasks.md 2d, atomicity requirement).
        if updated.enabled != strategy.enabled:
            await self._enablement_log.append(
                strategy.id, updated.enabled, self._clock.now()
            )

        await self._commit.commit()
        if updated.stop_loss_pct != strategy.stop_loss_pct:
            logger.info(
                "strategy stop level changed from %s to %s: strategy=%s author=%s "
                "seats_lowered=%d",
                format(strategy.stop_loss_pct.value, "f"),
                format(updated.stop_loss_pct.value, "f"),
                updated.id,
                updated.author_id,
                seats_lowered,
            )
        # Whoever holds a link opens the strategy, so when one began or stopped
        # working is answerable from the log, never the token itself; a link killed
        # and made again is how it rotates (K.D advisory A3).
        if (strategy.share_token is None) != (updated.share_token is None):
            logger.info(
                "strategy link %s: strategy=%s author=%s visibility=%s",
                "made" if updated.share_token is not None else "killed",
                updated.id,
                updated.author_id,
                updated.visibility.value,
            )
        return updated
