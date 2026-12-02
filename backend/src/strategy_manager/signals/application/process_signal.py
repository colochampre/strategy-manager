"""``ProcessDelivery``: the ``delivery.process`` job handler that works one
signal for ONE subscription (multi-user design AD5; tasks.md C.6). It was
``ProcessSignalHandler``, the ``signal.process`` handler of a single-user system,
and its body is the same: only the subject changed. Every use of the strategy's
author is now the delivery's user, the pool is that user's, the share is that
subscription's, and the halves it runs come from the job payload, written by
``FanOutSignal``, rather than from classifying the signal again.

It routes a signal by its ``PositionTransition`` (design.md's job handlers
table; "New scope in this slice: tasks 5.16-5.17 route by ``PositionTransition``
so a capital-RELEASING signal never takes the advisory lock").

A CONSUMES signal (opening a position, or the consuming half of a reverse)
goes through ``AllocateCapital`` — the only path that takes the advisory
lock. A RELEASES signal (closing a position) goes to ``ClosePosition``,
naming the allocation that originally opened the position, without ever
touching the lock: releasing work can only increase pool availability, so it
cannot over-allocate (design.md's "only capital-consuming work takes the
lock").

Closing used to be routed through ``PlaceOrder`` too, against the opening
reservation, and it could not work in any timing window — inside the
reservation's TTL the opening attempt already owned the UNIQUE
``execution_attempts.reservation_id`` row, and outside it the pre-submit
expiry re-check aborted the order. ``ClosePosition`` exists because a close
is a different operation: it reserves nothing, and its size comes from the
ledger rather than from an amount divided by a price.

This handler's work ends when the order is placed. What it filled at is
recorded by the ``execution.settle`` job, which ``PlaceOrder`` schedules
before it ever contacts the exchange.

``requested`` for a CONSUMES signal is derived from the SUBSCRIPTION's
``allocation_percent`` applied to the subscriber's pool BALANCE (design.md
§ "Order size never comes from the alert", percent base RESOLVED
2026-08-18; tasks.md 7.7/7.8) — never from the alert's ``position_size`` or
``contracts``, which are TradingView's *simulated* equity and have no
relationship to the real pool. ``decide()`` (slice 4) is unchanged and still
apportions ``granted <= requested`` against real availability: the percent
caps the *ask*, the advisory lock and ``decide()`` govern the *grant*. This
keeps `quantity = granted / price` exactly as specified.

**Two balance reads, deliberately.** Sizing the ask reads the pool balance
here, outside the lock; ``AllocateCapital`` then reads it again inside the
lock to compute real availability. That is safe: the money invariant depends
only on the in-lock read, so a balance that moved between the two can make the
*ask* slightly stale but can never over-allocate — ``decide()`` still clamps
``granted`` to what is actually available.

Do not "fix" this by moving the percent calculation inside ``AllocateCapital``.
That would couple the allocation engine to a per-strategy product policy it
has no business knowing: ``AllocateCapital``'s contract is "here is an amount,
allocate what you can", and how that amount was sized belongs to the caller.
Any other sizing rule — a manual allocation, a future risk model — must be
able to drive the same engine without changing it.

A REVERSE
transition is routed through the CONSUMES branch only (its consuming half);
fully closing the prior leg first is not implemented in this slice — this
is a known limitation, not a tested scenario, and is called out in the
apply-progress report.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from strategy_manager.allocation.application.allocate_capital import (
    ACCOUNT_SUSPENDED_SKIP_REASON,
    AUTHOR_SUSPENDED_SKIP_REASON,
    STRATEGY_OUT_OF_PLAN_SKIP_REASON,
    SUBSCRIPTION_OUT_OF_PLAN_SKIP_REASON,
    AllocateCapital,
    AllocateCommand,
)
from strategy_manager.allocation.application.ports import (
    PoolBalancePort,
    StrategyPolicyPort,
    StrategyPolicySnapshot,
)
from strategy_manager.allocation.domain.percent import requested_from_percent
from strategy_manager.execution.application.close_position import (
    CloseCommand,
    CloseResult,
)
from strategy_manager.execution.application.place_order import PlaceCommand, PlaceResult
from strategy_manager.execution.domain.execution_attempt import (
    ExecutionAttempt,
    ExecutionCause,
    ExecutionStatus,
)
from strategy_manager.execution.domain.market_symbol import is_perpetual, market_key
from strategy_manager.execution.domain.order import OrderSide
from strategy_manager.shared.application.ports import (
    AllocationModePort,
    CommitPort,
    SafetyEventWriterPort,
)
from strategy_manager.shared.domain.leverage import Leverage, LeverageAboveStopCap, max_leverage
from strategy_manager.shared.domain.mode import Mode
from strategy_manager.shared.domain.money import Currency, Money
from strategy_manager.shared.domain.safety_event import NewSafetyEvent, SafetyEventKind
from strategy_manager.shared.domain.trade_capability import TradeCapability, key_refusal
from strategy_manager.signals.application.close_after_open import CloseStep
from strategy_manager.signals.application.fan_out_signal import DeliveryHalves
from strategy_manager.signals.application.holding_guard import HoldingGuard
from strategy_manager.signals.application.ports import (
    BalanceRefreshPort,
    CurrentModePort,
    DeliveryOutcomePort,
    PoolKey,
    RefreshStatus,
    SubscriptionPlanPort,
    TradeCapabilityPort,
)
from strategy_manager.signals.domain.holding import HeldAllocation
from strategy_manager.signals.domain.outcome import SignalOutcome
from strategy_manager.signals.domain.position_transition import (
    PositionTransition,
    TransitionEffect,
    TransitionKind,
)

logger = logging.getLogger(__name__)

# Fallback code for a guard refusal that carries no ``reason`` (a stand-in
# guard, or a future branch that forgot one): still ``REJECTED``, never silent.
_UNCODED_GUARD_REFUSAL = "HOLDING_GUARD_REFUSED"

# What each set of halves needs of the signal's own classification. A delivery
# is told what to run by ``FanOutSignal``; this is the check that the signal
# still says the same, so a payload that disagrees with it runs nothing.
_EFFECTS_NEEDED: dict[DeliveryHalves, tuple[TransitionEffect, ...]] = {
    DeliveryHalves.OPEN: (TransitionEffect.CONSUMES,),
    DeliveryHalves.CLOSE: (TransitionEffect.RELEASES,),
    DeliveryHalves.BOTH: (TransitionEffect.RELEASES, TransitionEffect.CONSUMES),
}


def _consuming_side(next_position_size: Decimal) -> OrderSide:
    """Opening a long buys; opening a short sells."""
    return OrderSide.BUY if next_position_size > 0 else OrderSide.SELL


def _releasing_side(prior_position_size: Decimal) -> OrderSide:
    """Closing a long sells; closing a short buys."""
    return OrderSide.SELL if prior_position_size > 0 else OrderSide.BUY


_SUSPENSION_EVENT_KINDS = {
    ACCOUNT_SUSPENDED_SKIP_REASON: SafetyEventKind.OPENING_REFUSED_ACCOUNT_SUSPENDED,
    AUTHOR_SUSPENDED_SKIP_REASON: SafetyEventKind.OPENING_REFUSED_AUTHOR_SUSPENDED,
    # Paid plans (PP.3b, S4): an opening past a plan is refused like a suspended one, and
    # the subscriber reads it as a refusal in the panel.
    STRATEGY_OUT_OF_PLAN_SKIP_REASON: SafetyEventKind.OPENING_REFUSED_STRATEGY_OUT_OF_PLAN,
    SUBSCRIPTION_OUT_OF_PLAN_SKIP_REASON: SafetyEventKind.OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN,
}


def _pairs_text(policy: StrategyPolicySnapshot) -> str:
    """Renders a strategy's allowed pairs for a WARNING line. A seeded
    strategy can legitimately hold no prior signals at all, and ``[]`` reads
    as "nothing was computed" rather than "this strategy allows nothing
    yet" -- ``EMPTY`` says the second thing in words, so the owner is not
    left guessing which one happened (orchestrator addition to unit 2b)."""
    return ", ".join(sorted(policy.allowed_pairs)) if policy.allowed_pairs else "EMPTY"


def _new_side_holdable(symbol: str, next_position_size: Decimal) -> bool:
    """Whether a reverse's CONSUMING half can be held at all (spec:
    trade-execution § Reverse Completion; design.md § "Reverse wiring
    (A6)"). A perpetual market holds either side; on spot only a LONG can be
    held (bought outright) -- a SHORT on spot is the one case that keeps
    today's ``_note_unexecuted_tail`` behaviour."""
    return next_position_size > 0 or is_perpetual(symbol)


# Placeholder default for ``SignalContext.received_at`` so every test built
# before this field existed keeps constructing it without one. Never reaches
# ``HoldingGuard`` in practice: the guard only reads it once ``in_flight`` is
# True, and every caller supplies the real value (``SignalContextAdapter``
# asserts the signal's own ``received_at`` is set before it ever builds one).
_UNSET_RECEIVED_AT = datetime(1970, 1, 1, tzinfo=UTC)


# These replaced two dicts keyed by ``TransitionKind``, which could not express
# a reverse at all: a reverse consumes on one side and releases on the other,
# and which side is which depends on the DIRECTION of the flip, not on the kind.
# ``REVERSE`` was consequently mapped to a constant ``BUY``, so a strategy
# holding a long and told to flip short bought more long.
#
# Deriving both sides from the position sizes is correct for all five kinds and
# leaves nothing to keep in sync: the sign of the position after the order says
# what is being opened, the sign before it says what is being closed.


@dataclass(frozen=True, slots=True)
class SignalContext:
    """Everything ``ProcessDelivery`` needs about a signal to route and
    size an order, decoupled from ``signals``' own persistence model and
    from the ``allocation``/``execution`` modules' own aggregates.

    ``prior_reservation_id`` is the SUBSCRIPTION's own latest reservation on
    this strategy and symbol for an earlier signal — the reservation a closing
    (RELEASES) signal must execute against. ``None`` when the subscription has
    none (it never opened, or its opening was skipped), whatever other
    subscribers hold. ``own_reservation_id`` is the delivery's user's reservation
    for THIS signal."""

    strategy_id: UUID
    symbol: str
    price: Decimal
    position_size: Decimal
    prior_position_size: Decimal | None
    prior_reservation_id: UUID | None
    settlement_currency: str
    # Both added for the Existing-Position Guard (S2b). ``own_reservation_id``
    # is set only when THIS signal already produced a reservation -- a retry
    # of a job whose earlier attempt got as far as ``AllocateCapital`` -- and
    # is what lets ``HoldingGuard`` resume instead of re-checking a holding
    # its own prior attempt is what caused. ``received_at`` bounds how long
    # the guard keeps retrying in-flight work before it gives up.
    own_reservation_id: UUID | None = None
    received_at: datetime = _UNSET_RECEIVED_AT


@dataclass(frozen=True, slots=True)
class Delivery:
    """One signal reaching one subscription (migration ``0032``): who the work is
    for, and at what share. ``user_id`` is the subscriber, which is the strategy's
    author only when the author is the subscriber. Every read and write of a
    delivery's work is made as this user, in this user's pool, with this user's
    key; ``allocation_percent`` is the SUBSCRIPTION's share, not the strategy's, and
    ``leverage`` the subscription's own choice (decision 38), read with it."""

    delivery_id: UUID
    signal_id: UUID
    subscription_id: UUID
    user_id: UUID
    allocation_percent: Decimal
    leverage: Leverage


class UnknownDeliveryError(Exception):
    """A delivery that has no row, or a signal with no delivery for its author.
    A misconfiguration, not a business outcome: the job fails loudly."""


class DeliveryPort(Protocol):
    async def load(self, delivery_id: UUID) -> Delivery: ...


class SignalContextPort(Protocol):
    async def load(self, delivery: Delivery) -> SignalContext:
        """The signal as THIS subscription sees it: the prior position is the
        strategy's, the prior and own reservations are the subscription's."""
        ...


class PlaceOrderPort(Protocol):
    """Narrowed to exactly what ``ProcessDelivery`` calls, so a fake can
    stand in for ``PlaceOrder`` in unit tests without a full exchange stack.

    Placing is where this handler's responsibility ends. What the order
    filled at is settled by a separate job, so nothing here waits on the
    exchange to publish fills."""

    async def place(self, command: PlaceCommand) -> PlaceResult: ...


def _suspension_event(
    kind: SafetyEventKind,
    delivery: Delivery,
    context: SignalContext,
    policy: StrategyPolicySnapshot,
) -> NewSafetyEvent:
    """The subscriber's own event for an opening refused for a suspension. No detail: the
    kind says which suspension. Its source is the delivery, which has no order."""
    return NewSafetyEvent(
        user_id=delivery.user_id,
        kind=kind,
        strategy_id=context.strategy_id,
        allocation_id=None,
        exchange=str(policy.exchange),
        venue=policy.venue,
        symbol=market_key(context.symbol),
        detail={},
        delivery_id=delivery.delivery_id,
    )


class ClosePositionPort(Protocol):
    """The releasing counterpart of ``PlaceOrderPort``."""

    async def close(self, command: CloseCommand) -> CloseResult: ...


class ClosingAttemptsPort(Protocol):
    """The narrow slice of ``SqlAlchemyExecutionAttemptRepository`` the
    reverse-wiring release half reads (design.md § S5, "Idempotent release
    half"; S5b): whether a close already exists for the allocation about to
    be reversed, so a retry of this job never places a second close order.
    Declared here rather than imported from ``open_after_close`` -- the same
    narrow-Protocol-per-consumer convention ``ContinuationSeederPort``
    already follows in this file."""

    async def latest_close_for(
        self, user_id: UUID, allocation_id: UUID
    ) -> ExecutionAttempt | None: ...


class ContinuationSeederPort(Protocol):
    """The S5 continuation's seeding half (design.md § S5), called when the
    Existing-Position Guard DEFERS rather than proceeds or refuses --
    ``HoldingGuard``'s in-flight branch, rewired away from raising
    ``HoldingNotSettledYet`` into the queue's failure backoff (design.md §
    S5, amending S2). Implemented by
    ``signals.application.open_after_close.OpenAfterClose``, declared here
    rather than imported so neither file needs the other's class.

    The continuation is keyed by the DELIVERY (tasks.md C.8): each subscriber's
    half of a signal has its own chain.

    ``poll`` MUST be the next never-before-seeded step in this delivery's
    chain: 0 when deferred from a fresh ``handle()`` call, or the current
    poll plus one when deferred again from inside ``open_now`` -- seeding
    the SAME poll twice silently drops the continuation (design.md § S5,
    the poll-threading fix).

    ``replay_expected`` (design.md § "Reverse wiring (A6)", S5b) marks a
    seed that may legitimately already exist because the caller is
    re-running its own idempotent work -- the release half of a reverse
    re-seeding after its close already committed on an earlier attempt at
    this same job. Keeps a benign replay off the ERROR channel that a
    genuine chain-restarting collision still uses.

    Returns whether THIS call inserted the row (``True``) or found it
    already there (``False``). ``CloseOrphans`` (design.md § S6) uses this
    to decide whether a fresh close it is about to place is guaranteed to
    be awaited by the continuation THIS call just created, or only by
    whatever an EARLIER, already-durable row under the same key already
    committed to awaiting -- see its own docstring."""

    async def seed(
        self,
        delivery_id: UUID,
        awaited_allocation_ids: list[UUID],
        poll: int = 0,
        *,
        replay_expected: bool = False,
    ) -> bool: ...


class CloseAfterOpenPort(Protocol):
    """Whether a close may run yet, and the next poll of one that may not.
    Implemented by ``signals.application.close_after_open.CloseAfterOpen``.

    ``seed`` never commits: the caller's commit makes the next poll durable. ``poll``
    MUST be the next step of this delivery's chain, as ``ContinuationSeederPort``
    asks and for its reason: seeding a step that already ran is a no-op, and the
    chain would end there with nothing logged."""

    async def step(self, user_id: UUID, allocation_id: UUID) -> CloseStep: ...

    async def seed(self, delivery_id: UUID, halves: DeliveryHalves, poll: int) -> None: ...


class CloseOrphansPort(Protocol):
    """The REAL branch of ``HoldingGuard`` (design.md § S6; spec:
    capital-allocation § Real-Orphan Resolution via Close-Then-Open):
    called when the guard reports ``GuardOutcome.real_orphan_holdings``
    instead of proceeding, refusing or deferring for in-flight work --
    closes every one of the strategy's non-zero allocations on this market
    before the open is deferred via the S5 continuation. Implemented by
    ``signals.application.close_orphans.CloseOrphans``, declared here
    rather than imported per this file's own narrow-Protocol-per-consumer
    convention.

    ``next_poll`` MUST be the next never-before-seeded step in THIS
    signal's own chain -- 0 from a fresh ``handle()`` call, or the current
    poll plus one when reached again from inside ``open_now``. Mirrors
    ``ContinuationSeederPort``'s own ``poll`` contract exactly, and for the
    identical reason: this port places closes on the signal's behalf, so
    seeding the wrong (already-consumed) step here silently drops any
    fresh close it places with nothing left awaiting it."""

    async def close(
        self,
        delivery_id: UUID,
        pool: PoolKey,
        strategy_id: UUID,
        symbol: str,
        holdings: list[HeldAllocation],
        next_poll: int = 0,
        *,
        user_id: UUID,
        reference_price: Decimal | None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ProcessSignalResult:
    """``refused`` names a half of the transition that could not be executed
    and never will be, as opposed to one that failed and should be retried.

    A reverse on a spot pool is the case that needs it: the closing half runs
    and succeeds, and the opening half is impossible because spot cannot hold a
    short. Raising would retry a close that already happened; reporting plain
    success would hide that the position is now flat rather than flipped.

    ``failed`` is the other outcome: an execution that WAS attempted and was
    definitively rejected by the venue, as opposed to ``refused``'s half that
    could never be attempted at all. ``ClosePosition`` already logs the
    rejection; this field lets a caller such as the job handler see it too
    without going back to the execution attempt row.

    ``waiting`` is a close that has not run yet, because its opening is still in
    flight: the next poll is seeded, and nothing can be said of the delivery so far."""

    transition_kind: str
    reservation_id: UUID | None
    executed: bool
    refused: str | None = None
    failed: str | None = None
    waiting: bool = False


class ProcessDelivery:
    """Composes ``AllocateCapital`` (slice 4) and ``ExecuteReservation``
    (slice 5) — the ``delivery.process`` job's whole business logic
    (design.md's job handlers table), for one subscription."""

    def __init__(
        self,
        deliveries: DeliveryPort,
        signal_context: SignalContextPort,
        strategy_policy: StrategyPolicyPort,
        pool_balance: PoolBalancePort,
        holding_guard: HoldingGuard,
        balance_refresh: BalanceRefreshPort,
        allocate_capital: AllocateCapital,
        place_order: PlaceOrderPort,
        close_position: ClosePositionPort,
        open_after_close: ContinuationSeederPort,
        commit: CommitPort,
        closing_attempts: ClosingAttemptsPort,
        close_orphans: CloseOrphansPort,
        tradable_pools: Mapping[Mode, frozenset[tuple[str, str]]],
        outcomes: DeliveryOutcomePort,
        trade_capability: TradeCapabilityPort,
        user_mode: CurrentModePort,
        allocation_modes: AllocationModePort,
        close_after_open: CloseAfterOpenPort,
        safety_events: SafetyEventWriterPort,
        plan_standing: SubscriptionPlanPort,
    ) -> None:
        self._plan_standing = plan_standing
        self._safety_events = safety_events
        self._close_after_open = close_after_open
        self._deliveries = deliveries
        self._signal_context = signal_context
        self._strategy_policy = strategy_policy
        self._pool_balance = pool_balance
        self._holding_guard = holding_guard
        self._balance_refresh = balance_refresh
        self._allocate_capital = allocate_capital
        self._place_order = place_order
        self._close_position = close_position
        self._open_after_close = open_after_close
        self._commit = commit
        self._closing_attempts = closing_attempts
        self._close_orphans = close_orphans
        self._tradable_pools = tradable_pools
        self._outcomes = outcomes
        self._trade_capability = trade_capability
        self._user_mode = user_mode
        self._allocation_modes = allocation_modes

    async def handle(
        self, delivery_id: UUID, raw_halves: object, poll: int = 0
    ) -> ProcessSignalResult:
        """Works one delivery. ``raw_halves`` is the job payload's ``halves`` as it
        arrived: ``FanOutSignal`` wrote which half (or halves) this subscription
        runs, and it is never defaulted. A payload without a usable value is
        refused loudly instead of guessed.

        ``poll`` is how many times this delivery has already waited for its opening
        (``CloseAfterOpen``): the job payload's, 0 on the first run."""
        delivery = await self._deliveries.load(delivery_id)
        signal_id = delivery.signal_id
        context = await self._signal_context.load(delivery)
        transition = PositionTransition.classify(
            context.prior_position_size, context.position_size
        )
        halves = _parse_halves(raw_halves)
        if halves is None:
            return await self._refuse_halves(
                delivery,
                transition,
                "DELIVERY_HALVES_MISSING",
                f"delivery {delivery_id} of signal {signal_id} carries no usable halves "
                f"({raw_halves!r}); nothing was run for it",
            )
        if not all(effect in transition.effects for effect in _EFFECTS_NEEDED[halves]):
            return await self._refuse_halves(
                delivery,
                transition,
                "DELIVERY_HALVES_MISMATCH",
                f"delivery {delivery_id} of signal {signal_id} was told to run {halves.value}, "
                f"but the signal is a {transition.kind.value}; nothing was run for it",
            )
        policy = await self._strategy_policy.policy_for(context.strategy_id)

        # Archived-strategy refusal (decision 11; design.md § 8, "Signal
        # refusal"): runs immediately after ``policy_for``, before the
        # untradable-pool check -- the owner's instruction for a retired
        # strategy is "remove the alert", whatever its pool. It applies to
        # EVERY signal, opening or closing: decision 14 already guarantees an
        # archived strategy holds no position, so there is never a close for
        # this refusal to strand.
        if policy.archived:
            return await self._refuse_archived_strategy(delivery, context, transition, policy)

        # What can be traded depends on the mode, since the fake serves more venues
        # than the live adapters. A plain read before any lock: the lock decides an
        # opening's mode and refuses to go on if it is no longer this one (tasks.md
        # E.4). A close goes by the mode its allocation opened in (E.5), or a user
        # who went live could not close a simulated position (decision 26).
        mode = (
            await self._user_mode.current_mode(delivery.user_id)
            if halves is DeliveryHalves.OPEN or context.prior_reservation_id is None
            else await self._allocation_modes.mode_of(
                delivery.user_id, context.prior_reservation_id
            )
        )
        if (policy.exchange, policy.venue) not in self._tradable_pools[mode]:
            return await self._refuse_untradable_pool(
                delivery, context, transition, policy.exchange, policy.venue, mode
            )

        # The halves are what ``FanOutSignal`` decided this subscription runs, in
        # the order the domain states them: a reverse releases before it consumes.
        # The signal's own effects are ORDERED for that reason, and a delivery of a
        # reverse may run only one of them (a subscription that holds nothing
        # opens only; a LEAVING one closes only), so the payload picks and the
        # classification above only vouches for it.
        #
        # The previous routing asked ``CONSUMES in effects``, which for a
        # reverse matched the SECOND effect and skipped the first entirely.
        # With a consuming side hardcoded to BUY, a strategy holding a long and
        # told to flip short bought MORE long.
        if halves is DeliveryHalves.OPEN:
            return await self._handle_consumes(context, transition, policy, delivery, mode)
        result = await self._handle_releases(context, transition, policy, delivery, halves, poll)
        if halves is DeliveryHalves.CLOSE or result.waiting:
            return result
        if _new_side_holdable(context.symbol, context.position_size):
            # Reverse Completion (spec: trade-execution § Reverse
            # Completion; design.md § "Reverse wiring (A6)"): the open half
            # was already seeded, inside ``_handle_releases``, to run once
            # the close above settles FILLED -- there is no unexecuted tail
            # to report here, only a completion still in flight.
            return result
        return await self._note_unexecuted_tail(delivery, context, transition, result)

    async def open_now(self, delivery_id: UUID, poll: int = 0) -> ProcessSignalResult:
        """The S5 continuation's own entry point (design.md § S5, "all
        FILLED"): called by ``OpenAfterClose.poll()`` once every close it
        awaited has settled, for the delivery it was seeded for (tasks.md C.8): the
        open runs in that delivery's user's pool, at its subscription's share.
        Re-runs the Existing-Position Guard, the S3
        refresh and allocation from scratch -- not ``handle()``, since a
        continuation only ever awaits the CONSUMES side; the signal it
        carries was already classified as an opening signal the first time
        ``handle()`` ran and deferred it.

        Dedups on ``SignalContext.own_reservation_id`` (itself
        ``find_by_signal_id``, the very same lookup ``AllocateCapital.allocate``
        dedupes its own retries on) BEFORE touching anything: a continuation
        that already got as far as allocating for this signal is a no-op
        here, never a second reservation attempt. Re-running a continuation
        (a crash between its own commit and its job's ack, or a redelivered
        job) must never submit two opens -- ``execution_attempts
        .reservation_id``'s UNIQUE constraint (migration 0005) is the
        backstop if a race ever reached ``PlaceOrder`` twice regardless.

        **This check is a read, not a lock, and two GENUINELY concurrent
        deliveries both pass it** (verified 2026-09-22,
        ``tests/signals/application/test_open_now_concurrent_redelivery.py``):
        both read ``own_reservation_id is None`` before either commits.
        What actually stops the second open one step earlier than
        ``PlaceOrder`` is ``reservations.delivery_id``'s UNIQUE constraint
        (migration 0032; it was ``signal_id``'s, migration 0004, until two
        subscribers could each hold a reservation for one signal) -- with that
        constraint dropped, the same race produces two reservations, two
        attempts and two real orders. The
        loser raises the UNIQUE violation out of this method; ``WorkerRunner``
        logs it and ``queue.fail()`` schedules a retry, and the redelivery
        then finds ``own_reservation_id`` set and takes the no-op above. So
        the money invariant is held by the DATABASE here, not by this
        branch -- do not "simplify" either one away.

        ``poll`` is the poll number the continuation had already reached
        when it called this method. The guard can defer AGAIN here (some
        OTHER work now in flight, or the vacuous empty-awaited-ids case
        re-checking itself) -- if it does, ``_handle_consumes`` must seed
        ``poll + 1``, never restart the chain at 0 (orchestrator-found
        defect: seeding 0 again collides with the already-DONE poll 0 row
        and silently drops the continuation)."""
        delivery = await self._deliveries.load(delivery_id)
        context = await self._signal_context.load(delivery)
        transition = PositionTransition.classify(
            context.prior_position_size, context.position_size
        )
        if context.own_reservation_id is not None:
            return ProcessSignalResult(
                transition.kind.value, context.own_reservation_id, True
            )

        policy = await self._strategy_policy.policy_for(context.strategy_id)
        # Archived also refuses here (design.md § 8: "It also runs in
        # open_now()") -- a strategy archived while this continuation was
        # in flight must not open once the awaited close(s) settle.
        # ``close_executed``: the continuation only runs after every awaited
        # close settled, so for a REVERSE the close half has executed by now
        # (decision 26, design.md § E).
        close_executed = transition.kind is TransitionKind.REVERSE
        if policy.archived:
            return await self._refuse_archived_strategy(
                delivery, context, transition, policy, close_executed=close_executed
            )
        # ``handle`` checked this for the mode of that moment; the opening below is
        # a new decision, and the mode can have moved while the close settled.
        mode = await self._user_mode.current_mode(delivery.user_id)
        if (policy.exchange, policy.venue) not in self._tradable_pools[mode]:
            return await self._refuse_untradable_pool(
                delivery,
                context,
                transition,
                policy.exchange,
                policy.venue,
                mode,
                close_executed=close_executed,
            )
        return await self._handle_consumes(
            context,
            transition,
            policy,
            delivery,
            mode,
            next_poll=poll + 1,
            close_executed=close_executed,
        )

    async def _handle_consumes(
        self,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        delivery: Delivery,
        mode: Mode,
        next_poll: int = 0,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        signal_id = delivery.signal_id
        # A suspended account opens nothing (public-site LS9, PS.13 S3), and neither does a
        # strategy whose author is suspended (S4). Both gate the OPENING effect only, so
        # they live in this method and never in ``_handle_releases`` or above the
        # OPEN/CLOSE split of ``handle``: a close, and the close half of a REVERSE, must
        # keep running. They come FIRST, before the allowlist and the leverage cap, so
        # the reason a user reads is the suspension, whatever else is also wrong. The
        # account is asked before the author: it is the subscriber's own state. Both are
        # asked again in the pool lock by ``AllocateCapital``, in whatever mode.
        if await self._user_mode.is_suspended(delivery.user_id):
            return await self._refuse_suspension(
                delivery,
                context,
                transition,
                policy,
                kind=SafetyEventKind.OPENING_REFUSED_ACCOUNT_SUSPENDED,
                reason=ACCOUNT_SUSPENDED_SKIP_REASON,
                why="the account is suspended",
                close_executed=close_executed,
            )
        if policy.author_suspended:
            return await self._refuse_suspension(
                delivery,
                context,
                transition,
                policy,
                kind=SafetyEventKind.OPENING_REFUSED_AUTHOR_SUSPENDED,
                reason=AUTHOR_SUSPENDED_SKIP_REASON,
                why="the strategy's author is suspended",
                close_executed=close_executed,
            )
        # Paid plans (PP.3b, S4): the same gate, on the opening effect only, for a strategy
        # past its author's plan and for a subscription past its subscriber's. Asked after
        # the suspensions so the reason a user reads is the suspension, and both again in
        # the pool lock by ``AllocateCapital``. A close, and the close half of a REVERSE,
        # never reach this method.
        if policy.strategy_out_of_plan:
            return await self._refuse_suspension(
                delivery,
                context,
                transition,
                policy,
                kind=SafetyEventKind.OPENING_REFUSED_STRATEGY_OUT_OF_PLAN,
                reason=STRATEGY_OUT_OF_PLAN_SKIP_REASON,
                why="the strategy ranks past its author's plan",
                close_executed=close_executed,
            )
        if await self._plan_standing.subscription_out_of_plan(delivery.subscription_id):
            return await self._refuse_suspension(
                delivery,
                context,
                transition,
                policy,
                kind=SafetyEventKind.OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN,
                reason=SUBSCRIPTION_OUT_OF_PLAN_SKIP_REASON,
                why="the subscription ranks past its subscriber's plan",
                close_executed=close_executed,
            )

        # Unlisted-pair refusal (decision 1; design.md § 7, "Where the
        # allowlist applies: opens only") runs BEFORE even the Existing-
        # Position Guard -- it gates the OPENING effect only, so it belongs
        # in this method and never in ``_handle_releases``. Covers both a
        # fresh ``handle()`` call and the ``open_now()`` continuation, since
        # both reach this same method.
        if market_key(context.symbol) not in policy.allowed_pairs:
            return await self._refuse_unlisted_pair(
                delivery, context, transition, policy, close_executed=close_executed
            )

        # Leverage-above-stop-cap refusal (subscriber-safety D5): a seat left above the
        # cap of its strategy's stop level (the author widened the stop after it was
        # set) opens nothing live, since its stop would lie beyond its liquidation price.
        # Its leverage is NOT changed for the user, and a close is never asked this: only
        # this method opens. Like the key refusal below it guards what a venue would
        # execute, so a simulated opening is not asked.
        if mode is Mode.LIVE and delivery.leverage.value > max_leverage(policy.stop_loss_pct):
            return await self._refuse_leverage_above_stop_cap(
                delivery, context, transition, policy, close_executed=close_executed
            )

        # Read-only / keyless exchange refusal (decisions 18 and 20; design.md
        # § 4a): a LIVE open on an exchange whose active key cannot trade, or
        # that has no active key, is refused here instead of failing at the
        # venue after a reservation was taken. Placed after the allowlist
        # refusal and before the guard, the refresh and the lock, and only in
        # this method, so a close is never refused by it and ``open_now`` (the
        # REVERSE continuation) is covered. A simulated open needs no key that can
        # trade (decision 13), so it is not asked. The key asked about is the
        # delivery's user's, i.e. the subscriber's (multi-user design AD8, C.6).
        if mode is Mode.LIVE:
            capability = await self._trade_capability.capability(
                delivery.user_id, policy.exchange
            )
            if capability is not TradeCapability.TRADE_CAPABLE:
                return await self._refuse_read_only_exchange(
                    delivery,
                    context,
                    transition,
                    policy,
                    capability,
                    close_executed=close_executed,
                )

        # The Existing-Position Guard (spec: capital-allocation §
        # Existing-Position Guard) runs BEFORE anything else in this branch --
        # neither a refusal nor a deferral here may ever reach
        # ``AllocateCapital.allocate()`` (design.md § "Guard order").
        pool: PoolKey = (policy.exchange, policy.venue, policy.settlement_currency)
        guard_outcome = await self._holding_guard.check(
            user_id=delivery.user_id,
            pool=pool,
            strategy_id=context.strategy_id,
            symbol=context.symbol,
            own_reservation_id=context.own_reservation_id,
            received_at=context.received_at,
        )
        if not guard_outcome.proceed:
            if guard_outcome.refused is not None:
                return await self._reject(
                    delivery,
                    transition,
                    guard_outcome.reason or _UNCODED_GUARD_REFUSAL,
                    guard_outcome.refused,
                    close_executed=close_executed,
                )
            if guard_outcome.real_orphan_holdings is not None:
                # Real-Orphan Resolution via Close-Then-Open (spec:
                # capital-allocation; design.md § S6): the guard never
                # closes anything itself (see ``HoldingGuard``'s own
                # docstring) -- this is the caller that does, exactly like
                # the in-flight branch below seeds its own continuation
                # rather than the guard doing it. The open is scheduled,
                # not refused, so this reports the same shape the
                # in-flight deferral below does. ``next_poll`` is threaded
                # through exactly like the in-flight branch's own seed
                # call just below -- 0 from a fresh ``handle()``, poll + 1
                # from inside ``open_now`` -- so a re-entry that still
                # finds a REAL orphan (a second allocation surfacing once
                # the first is out of the way, or a worker-crash replay)
                # never reseeds an already-consumed step (orchestrator
                # review of `ee640d6`, "a close can be placed with no live
                # continuation awaiting it").
                #
                # Decision 25 (5b.8): the delivery is PROCESSING while the
                # orphan is closed and the open waits. ``CloseOrphans`` seeds
                # the continuation and then commits -- inside its first
                # ``ClosePosition.close`` (SUBMITTED, or the NOT_CLOSABLE
                # commit) or, when nothing needed closing, its own final
                # commit -- so the status is staged here, BEFORE that call,
                # and rides that same first commit as the seed. That takes
                # the delivery's row lock ahead of the close's own inserts;
                # every path to that row for one delivery takes it in this same
                # order, so it cannot cross-wait with itself.
                await self._outcomes.record(delivery.delivery_id, SignalOutcome.processing())
                await self._close_orphans.close(
                    delivery_id=delivery.delivery_id,
                    pool=pool,
                    strategy_id=context.strategy_id,
                    symbol=context.symbol,
                    holdings=guard_outcome.real_orphan_holdings,
                    next_poll=next_poll,
                    user_id=delivery.user_id,
                    reference_price=context.price,
                )
                return ProcessSignalResult(transition.kind.value, None, False)
            # DEFERRED (design.md § S5, amending S2): work is still in
            # flight but has not settled yet. Seed a continuation instead of
            # raising into the queue's failure backoff, which could exhaust
            # before the 600s bound and end this signal as a silent FAILED
            # job with no WARNING. ``next_poll`` is 0 on a fresh ``handle()``
            # call and ``open_now``'s own poll + 1 when THIS deferral was
            # reached from inside a continuation already in flight --
            # seeding 0 again there would collide with the already-DONE
            # poll 0 row and silently drop the chain.
            await self._open_after_close.seed(
                delivery.delivery_id, guard_outcome.awaited_allocation_ids or [], poll=next_poll
            )
            # Decision 25 (5b.8): the open is deferred, not decided. PROCESSING
            # is staged on the very commit that makes the seed durable, so a
            # signal is never PROCESSING without a continuation to finish it
            # (or the reverse). The delivery's row lock is the last one taken.
            await self._outcomes.record(delivery.delivery_id, SignalOutcome.processing())
            await self._commit.commit()
            return ProcessSignalResult(transition.kind.value, None, False)

        # On-Demand Balance Refresh Before Allocation (spec: capital-
        # allocation § On-Demand Balance Refresh Before Allocation; design.md
        # § S3) -- the LAST remote read before the sizing read below and the
        # advisory lock ``AllocateCapital`` acquires. FALLBACK is not a
        # refusal: the stale-but-young-enough snapshot sizes the trade exactly
        # as if the refresh had succeeded. Only UNAVAILABLE refuses, and only
        # here can the ERROR name the signal, the strategy and the symbol --
        # ``RefreshPoolBalance`` itself never sees any of the three, only the
        # pool.
        # The SUBSCRIBER's pool (C.6), here and in the sizing read below: a
        # delivery is allocated in its own user's pool, never the author's.
        refresh_outcome = await self._balance_refresh.refresh(
            delivery.user_id, policy.exchange, policy.venue, policy.settlement_currency
        )
        if refresh_outcome.status is RefreshStatus.UNAVAILABLE:
            refused = (
                f"balance for pool ({policy.exchange}, {policy.venue}, "
                f"{policy.settlement_currency}) is unavailable ({refresh_outcome.reason}); "
                f"refusing signal {signal_id} for strategy {context.strategy_id} on "
                f"{context.symbol}"
            )
            logger.error("refusing signal, balance unavailable: %s", refused)
            return await self._reject(
                delivery,
                transition,
                "BALANCE_UNAVAILABLE",
                refused,
                close_executed=close_executed,
            )

        pool_balance = await self._pool_balance.read(
            delivery.user_id, policy.exchange, policy.venue, policy.settlement_currency
        )
        # Sized from the pool's TOTAL, never from what is still free: the same
        # percentage must ask for the same amount whether or not other
        # strategies already hold positions. ``decide()`` still caps the grant
        # at what is actually available. The percentage is the SUBSCRIPTION's:
        # each subscriber sizes the same signal from their own pool and share.
        requested = Money(
            amount=requested_from_percent(pool_balance.total, delivery.allocation_percent),
            currency=Currency(policy.settlement_currency),
        )
        if requested.amount <= 0:
            return await self._refuse_non_positive_request(
                context,
                transition,
                policy,
                delivery,
                pool_balance.total,
                close_executed=close_executed,
            )

        result = await self._allocate_capital.allocate(
            AllocateCommand(
                signal_id=signal_id,
                strategy_id=context.strategy_id,
                requested=requested,
                user_id=delivery.user_id,
                delivery_id=delivery.delivery_id,
                pre_checked_mode=mode,
            )
        )

        if result.reservation_id is None:
            suspension_kind = _SUSPENSION_EVENT_KINDS.get(result.skip_reason or "")
            if suspension_kind is not None:
                # A suspension that landed in the lock (PS.13 S3, S4). ``AllocateCapital``
                # has no safety-event port and already committed the REJECTED outcome, so
                # the subscriber's event is written here, in a commit of its own. Its
                # source (the delivery) is UNIQUE and ``record`` drops a repeat, so a
                # re-run is harmless; a crash between the two commits is the one window
                # that leaves the REJECTED outcome without its event.
                await self._safety_events.record(
                    _suspension_event(suspension_kind, delivery, context, policy)
                )
                await self._commit.commit()
            return ProcessSignalResult(transition.kind.value, None, False)

        await self._place_order.place(
            PlaceCommand(
                user_id=delivery.user_id,
                delivery_id=delivery.delivery_id,
                reservation_id=result.reservation_id,
                symbol=context.symbol,
                side=_consuming_side(context.position_size),
                price=context.price,
                # The level the cap above was checked against (SS.3 advisory): the strategy
                # is not read again, so the stop placed is the one the cap allowed.
                stop_loss_pct=policy.stop_loss_pct,
                leverage=delivery.leverage,
            )
        )
        return ProcessSignalResult(transition.kind.value, result.reservation_id, True)

    async def _handle_releases(
        self,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        delivery: Delivery,
        halves: DeliveryHalves,
        poll: int,
    ) -> ProcessSignalResult:
        """A close carries no price, because nothing about its size is derived
        from one. The allocation it works is THIS subscription's
        (``context.prior_reservation_id``), never another subscriber's.
        ``ClosePosition`` reads the ledger for what the opening allocation
        actually acquired.

        For a REVERSE whose new side is holdable (design.md § "Reverse
        wiring (A6)"), the S5 continuation is seeded to await THIS close
        before it is placed.

        **Idempotent release half, generalised to every close path** (spec:
        trade-execution § "A retried close is not re-sent"; design.md § S6):
        a non-FAILED close already recorded for the allocation means an
        earlier attempt already placed and committed it -- skip straight to
        re-seeding (reverse-wiring only) or to reporting success (any
        close), never place a second order. This used to be scoped to the
        reverse-wiring release half only (S5b); a plain close had no such
        check at all, and with migration 0021 relaxing the UNIQUE
        constraint to SUBMITTED-only, a retried plain close would otherwise
        place a genuine second closing order rather than merely hitting a
        database error.
        """
        signal_id = delivery.signal_id
        if context.prior_reservation_id is None:
            # Decision 27 (design.md § B): a releasing signal with nothing to
            # release. Nothing closes and nothing opens, exactly as before;
            # what is new is that it says so once and ends REJECTED instead of
            # staying ACCEPTED with no trace. The message is the logged one.
            refused = (
                f"signal {signal_id} for strategy {context.strategy_id} asks to "
                f"{transition.kind.value} {context.symbol}, but the strategy holds no "
                "position to close (no prior reservation); nothing was closed"
            )
            if halves is DeliveryHalves.BOTH:
                refused += ", and the new side was not opened"
            logger.warning("%s", refused)
            return await self._reject(delivery, transition, "NO_POSITION_TO_CLOSE", refused)

        held_back = await self._hold_back_for_opening(
            context, transition, delivery, halves, poll, context.prior_reservation_id
        )
        if held_back is not None:
            return held_back

        # Unlisted-pair WARNING, closing anyway (decision 15; design.md §
        # 7, "A releasing signal is never refused by the allowlist"). A
        # close for an unlisted pair exists only because the pair WAS
        # listed when the position opened -- refusing it would strand the
        # position, exactly what decision 14 exists to prevent for archive.
        # This is a WARNING, not a refusal: it never returns early, and the
        # close below always proceeds.
        pair_key = market_key(context.symbol)
        if pair_key not in policy.allowed_pairs:
            logger.warning(
                "pair %s (%s) is no longer in strategy %s's allowed pairs [%s]; "
                "closing anyway (signal %s)",
                context.symbol,
                pair_key,
                context.strategy_id,
                _pairs_text(policy),
                signal_id,
            )

        # Only a delivery that runs BOTH halves has an open to wait for the close:
        # a LEAVING subscription closes alone and never opens.
        is_reverse_wiring = halves is DeliveryHalves.BOTH and _new_side_holdable(
            context.symbol, context.position_size
        )

        existing_close = await self._closing_attempts.latest_close_for(
            delivery.user_id, context.prior_reservation_id
        )
        if (
            existing_close is not None
            and existing_close.cause is ExecutionCause.STOP
            and not is_reverse_wiring
        ):
            # The allocation's protective stop fired at the venue and the stop watcher
            # booked it (SS.7). The strategy's close finds the position already gone:
            # nothing to send and nothing to refuse, so the delivery ends PROCESSED.
            # A reverse is not here: it seeds below and opens on that close.
            logger.info(
                "signal %s for strategy %s asks to %s %s, but the position "
                "(%s) was already closed by its protective stop (attempt %s); "
                "nothing was sent",
                signal_id,
                context.strategy_id,
                transition.kind.value,
                context.symbol,
                context.prior_reservation_id,
                existing_close.id,
            )
            await self._outcomes.record(
                delivery.delivery_id, SignalOutcome.processed("ALREADY_CLOSED_BY_STOP")
            )
            await self._commit.commit()
            return ProcessSignalResult(transition.kind.value, context.prior_reservation_id, True)
        if (
            existing_close is not None
            and existing_close.status is not ExecutionStatus.FAILED
            and existing_close.delivery_id != delivery.delivery_id
            and not is_reverse_wiring
        ):
            # Not a retry of THIS delivery's close: something else already closed
            # that allocation (another delivery, or a booked reconciliation).
            # ``latest_before`` returns the subscription's latest reservation in ANY
            # status, so a subscriber whose awaited opening never held anything (PR C
            # verifier, B1a) lands on an earlier round trip's. Reporting success here
            # would leave the delivery ACCEPTED for ever.
            #
            # A reverse that wires its open is NOT refused: it seeds below and waits
            # for that close, as it always did. Two reverses queued back to back
            # (B1b) meet exactly this, the first one's close, and the first one's
            # continuation is superseded by the second: refusing would leave the
            # subscriber flat while the strategy holds a side.
            refused = (
                f"signal {signal_id} for strategy {context.strategy_id} asks to "
                f"{transition.kind.value} {context.symbol}, but the position it would "
                f"close ({context.prior_reservation_id}) was already closed by close "
                f"attempt {existing_close.id}, which is not this delivery's; nothing "
                "was closed"
            )
            if halves is DeliveryHalves.BOTH:
                refused += ", and the new side was not opened"
            logger.warning("%s", refused)
            return await self._reject(delivery, transition, "NO_POSITION_TO_CLOSE", refused)
        if existing_close is not None:
            if existing_close.status is not ExecutionStatus.FAILED:
                if is_reverse_wiring:
                    await self._open_after_close.seed(
                        delivery.delivery_id,
                        [context.prior_reservation_id],
                        poll=0,
                        replay_expected=True,
                    )
                    await self._commit.commit()
                return ProcessSignalResult(
                    transition.kind.value, context.prior_reservation_id, True
                )
            if is_reverse_wiring and existing_close.refused_as_already_flat:
                # SS.7, owner decision 2026-11-13 (A): the venue refused the close
                # because the stop had already flattened the position. Not a failure:
                # the continuation this close seeded waits for the stop's booking and
                # then opens. No new close, and nothing to report.
                return ProcessSignalResult(
                    transition.kind.value, context.prior_reservation_id, True
                )
            if is_reverse_wiring:
                # FAILED close on a replay of the reverse-wiring release
                # half (design.md § S6, "Edge case carried from S5b
                # review"): the poll=0 continuation THIS close already
                # seeded (and whose commit made both durable together)
                # either already abandoned on seeing this FAILED row, or
                # will the next time it runs -- reseeding poll 0 again here
                # is a no-op against the same dedupe_key. Placing a FRESH
                # close here would leave it with NO live continuation
                # awaiting it: the reverse could fill and end flat with
                # nothing above INFO logged, exactly the A6 violation this
                # exists to prevent. So this does NOT retry -- it reports
                # the same failure the first attempt already recorded and
                # logged (S1's ERROR already fired). A genuinely new close
                # needs a genuinely new signal, not a redelivery of this
                # job.
                return ProcessSignalResult(
                    transition.kind.value,
                    context.prior_reservation_id,
                    False,
                    failed=existing_close.error,
                )
            # A plain (non-reverse) close: a FAILED attempt does not block a
            # retry (spec: trade-execution § Retryable Close, Single
            # In-Flight Attempt) -- there is no continuation depending on
            # this one, so falling through to a fresh close below is safe.

        if is_reverse_wiring:
            # Seeded BEFORE the close so ``ClosePosition``'s own commit
            # (close_position.py) makes the seed and the new closing
            # attempt durable together (design.md § S5, "Who seeds the
            # continuation"). ``replay_expected`` covers a redelivery of
            # this exact job whose seed at this same poll already
            # committed -- this job's own idempotent step recurring, not a
            # chain restart.
            await self._open_after_close.seed(
                delivery.delivery_id,
                [context.prior_reservation_id],
                poll=0,
                replay_expected=True,
            )

        close_result = await self._close_position.close(
            CloseCommand(
                user_id=delivery.user_id,
                allocation_id=context.prior_reservation_id,
                strategy_id=context.strategy_id,
                exchange=policy.exchange,
                venue=policy.venue,
                settlement_currency=policy.settlement_currency,
                symbol=context.symbol,
                side=_releasing_side(_prior_of(context)),
                signal_id=signal_id,
                delivery_id=delivery.delivery_id,
                reference_price=context.price,
                cause=ExecutionCause.SIGNAL,
            )
        )
        if close_result.status in ("FAILED", "NOT_CLOSABLE"):
            # NOT_CLOSABLE is ClosePosition's OWN definitive end for a
            # residual no order can close (dust) -- reported the same way a
            # venue rejection is, so this job ends DONE rather than FAILED,
            # and never retries a close that could never succeed.
            return ProcessSignalResult(
                transition.kind.value,
                context.prior_reservation_id,
                False,
                failed=close_result.error,
            )
        return ProcessSignalResult(transition.kind.value, context.prior_reservation_id, True)

    async def _refuse_non_positive_request(
        self,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        delivery: Delivery,
        pool_total: Decimal,
        *,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Refuse a signal whose ask sizes to nothing, before the engine and
        before the pool's advisory lock.

        Observed in production 2026-09-23: the owner moved their capital into
        Binance/Bybit "Earn", so the pool snapshot read 0 and ``requested =
        total * percent / 100`` was zero. ``AllocateCapital`` answers that
        with ``InvalidAllocationRequestError`` — correctly, since "allocate
        zero" is not a request it can serve — and nothing on this path caught
        it, so the job raised into the queue's failure backoff and the worker
        recomputed the identical zero at 30s, 60s, 120s and 240s before giving
        up FAILED.

        An empty pool (or a 0% strategy) is a STATE OF THE WORLD, not a
        transient fault: no amount of retrying can change either number, so
        retrying is pure noise and the eventual FAILED job says "this broke"
        about something that merely had no capital to work with. Refusing is
        the same shape the untradable-pool check and S3's UNAVAILABLE branch
        already use — ``refused``, executed ``False``, no exception — so
        ``handle_signal_process`` finishes normally and the job ends DONE.

        WARNING, not ERROR, and that is deliberate rather than incidental. S3
        logs ERROR because a balance it could not READ is an infrastructure
        fault the owner must fix; this line reports a balance read perfectly
        well that simply holds nothing, exactly like ``_refuse_untradable_
        pool``'s configuration state, which is WARNING for the same reason.

        Both numbers are named because the refusal has two causes that look
        identical from the outside: an empty pool and a strategy configured at
        0%. One line carrying the pool total AND the percent tells them apart
        without a database query. The signal's payload is deliberately NOT
        logged: nothing about the alert took part in this decision — the ask
        comes from the pool and the policy alone.

        **Scope of this guard.** It belongs here and only here. This is the
        one place on the signal path that sizes an ask, and ``open_now``'s
        continuation reaches it through this same method, so both entry points
        are covered by the single check. ``_handle_releases`` needs no
        counterpart: a close reserves nothing and takes its size from the
        ledger rather than from a percent of a balance, so an empty pool
        cannot make it ask for zero — and refusing a close because the wallet
        is empty would strand an open position. ``AllocateCapital``'s other
        pre-lock rejections are left exactly as they are: a currency mismatch
        and an unknown pool are misconfigurations that MUST stay loud, and
        they were never reachable from this arithmetic anyway.
        """
        pool = f"({policy.exchange}, {policy.venue}, {policy.settlement_currency})"
        refused = (
            f"pool {pool} sizes to nothing for strategy {context.strategy_id} on "
            f"{context.symbol}: {delivery.allocation_percent}% of a {pool_total} total "
            "is not a positive amount. No order was placed and no capital was "
            "reserved; this is not retried, because neither number can change "
            "without the owner changing it."
        )
        logger.warning("refusing signal, nothing to allocate: %s", refused)
        return await self._reject(
            delivery, transition, "NOTHING_TO_ALLOCATE", refused, close_executed=close_executed
        )

    async def _refuse_archived_strategy(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        *,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Decision 11: an archived strategy's signal is persisted unchanged
        by the webhook (``ingest_signal.py`` performs no strategy lookup at
        ingress) and refused HERE, during processing -- so a refused signal
        follows exactly the same shape every other pre-lock refusal on this
        path already does: one WARNING, ``ProcessSignalResult.refused`` set,
        no exception raised, the job ends DONE like any other. Called from
        both ``handle()`` (design.md § 8, "immediately after policy_for,
        before the untradable-pool check") and ``open_now()`` (the same
        section: "It also runs in open_now()"), so a strategy archived while
        an S5 continuation was in flight is refused once the awaited close(s)
        settle, instead of opening a position nothing will ever be allowed to
        close.

        The WARNING text is verbatim per design.md § 8: whoever reads the
        log (there is no persisted signal-status column that distinguishes
        a refusal from a fully processed signal today -- see this unit's
        apply-progress for that finding) gets the exact instruction to act
        on, not a paraphrase.
        """
        refused = (
            f"signal {delivery.signal_id} for ARCHIVED strategy {policy.name} "
            f"({context.strategy_id}) refused; remove its TradingView alert"
        )
        logger.warning(refused)
        return await self._reject(
            delivery, transition, "STRATEGY_ARCHIVED", refused, close_executed=close_executed
        )

    async def _refuse_unlisted_pair(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        *,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Decision 1/15: an OPENING signal for a pair not on the strategy's
        allowed-pairs list is refused before the Existing-Position Guard,
        the balance refresh and the pool's advisory lock -- no reservation
        is ever created for it (design.md § 7). Compared via ``market_key()``
        on both sides, so a signal spelled ``ETHUSDT.P`` (TradingView/Bybit)
        or ``ETHUSDT_PERP`` (Pionex) matches a pair stored as ``ETHUSDT``.

        A strategy with an EMPTY allowed-pairs list (a seeded strategy with
        no prior signals, decision 13) refuses every opening signal it
        receives -- ``_pairs_text`` renders that state as the word ``EMPTY``
        rather than an ambiguous ``[]``, so the owner is never left guessing
        whether the list failed to load or was deliberately left empty.
        """
        pair_key = market_key(context.symbol)
        refused = (
            f"signal {delivery.signal_id} for strategy {context.strategy_id} opens "
            f"{context.symbol} ({pair_key}), which is not in its allowed pairs "
            f"[{_pairs_text(policy)}]; refusing the open, no capital reserved"
        )
        logger.warning(refused)
        return await self._reject(
            delivery, transition, "PAIR_NOT_ALLOWED", refused, close_executed=close_executed
        )

    async def _refuse_suspension(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        *,
        kind: SafetyEventKind,
        reason: str,
        why: str,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Refuse an OPENING before the guard, the refresh and the pool lock: no
        reservation exists for it. A ``REJECTED`` outcome through ``_reject``, with the
        subscriber's safety event on the same commit (detail empty: the reason is the
        kind), so the user reads it in the panel and nothing is silent."""
        refused = (
            f"signal {delivery.signal_id} for strategy {policy.name} ({context.strategy_id}) "
            f"refused: {reason}, {why}; user={delivery.user_id} "
            f"subscription={delivery.subscription_id}; no capital reserved"
        )
        logger.warning("%s", refused)
        return await self._reject(
            delivery,
            transition,
            reason,
            refused,
            close_executed=close_executed,
            safety_event=_suspension_event(kind, delivery, context, policy),
        )

    async def _refuse_leverage_above_stop_cap(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        *,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Refuse a LIVE opening of a seat above the cap of its strategy's stop level,
        before the guard, the balance refresh and the pool's advisory lock: no
        reservation is ever created for it. Recorded as a ``REJECTED`` outcome through
        ``_reject`` like the other pre-lock refusals, so it is never silent (the user's
        safety event for it arrives with the events table, SS.10)."""
        maximum = max_leverage(policy.stop_loss_pct)
        refused = (
            f"signal {delivery.signal_id} for strategy {policy.name} ({context.strategy_id}) "
            f"refused: LEVERAGE_ABOVE_STOP_CAP, the seat trades at x{delivery.leverage.value} "
            f"and a stop of {format(policy.stop_loss_pct, 'f')}% allows at most x{maximum}; "
            f"user={delivery.user_id} subscription={delivery.subscription_id}; "
            "no capital reserved"
        )
        logger.warning("%s", refused)
        # SS.10: the subscriber sees this refusal in the panel. It rides the REJECTED
        # outcome's commit, and its source is the delivery: no order, no allocation.
        event = NewSafetyEvent(
            user_id=delivery.user_id,
            kind=SafetyEventKind.OPENING_REFUSED_LEVERAGE_CAP,
            strategy_id=context.strategy_id,
            allocation_id=None,
            exchange=str(policy.exchange),
            venue=policy.venue,
            symbol=market_key(context.symbol),
            detail={
                "requested_leverage": str(delivery.leverage.value),
                "max_leverage": str(maximum),
                "stop_loss_pct": format(policy.stop_loss_pct, "f"),
            },
            delivery_id=delivery.delivery_id,
        )
        return await self._reject(
            delivery,
            transition,
            LeverageAboveStopCap.reason_code,
            refused,
            close_executed=close_executed,
            safety_event=event,
        )

    async def _refuse_read_only_exchange(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        policy: StrategyPolicySnapshot,
        capability: TradeCapability,
        *,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Decisions 18 and 20: refuse an OPENING signal on an exchange that
        cannot execute it, before the guard, the balance refresh and the pool's
        advisory lock -- no reservation is ever created for it.

        ``READ_ONLY`` (an active key that cannot trade) and ``NO_KEY`` (a
        DEGRADED exchange: never keyed, or deleted under decision 22) are
        different problems with different fixes, so they carry different
        reason codes and different WARNING texts; both name the exchange and
        both tell the owner where to fix it. With decision 20 this check is
        the sole mechanism that refuses a live open on a keyless exchange.

        Never silent (decision 25): the refusal is recorded as a ``REJECTED``
        outcome through ``_reject``, exactly like the other pre-lock
        refusals. A key replaced or deleted after this read is refused again in
        the lock (``AllocateCapital``), with the same reason; one that goes after
        the lock fails at the venue as any refused write does today.
        """
        code, reason = key_refusal(capability, policy.exchange)
        refused = (
            f"signal {delivery.signal_id} for strategy {policy.name} ({context.strategy_id}) "
            f"refused: {reason}; no capital reserved"
        )
        logger.warning("%s", refused)
        return await self._reject(
            delivery, transition, code, refused, close_executed=close_executed
        )

    async def _refuse_untradable_pool(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        exchange: str,
        venue: str,
        mode: Mode,
        *,
        close_executed: bool = False,
    ) -> ProcessSignalResult:
        """Refuse THIS signal, and only this one.

        The pool reaches the reservation, the attempt and the ledger row
        without ever selecting an adapter, so a strategy on a pool the
        registered adapters cannot trade would have its size computed from one
        wallet and its order sent to another -- a futures pool sized against
        the futures balance and executed on spot, or a Binance pool executed
        against a Bybit account.

        The check sits here, before allocation, because refusing once a
        reservation exists means capital is already held for a trade that
        cannot be placed correctly.

        It refuses per signal rather than at startup on purpose: a pool nobody
        is trading is not a reason to stop the pools somebody is. The operator
        still learns about it at startup, as a warning that names the pools
        without taking the process down with them.
        """
        served = ", ".join(sorted(f"{e}/{v}" for e, v in self._tradable_pools[mode]))
        refused = (
            f"strategy {context.strategy_id} trades on {exchange}/{venue}, which "
            f"no registered exchange adapter serves ({served or 'nothing'}). "
            "No order was placed and no capital was reserved."
        )
        logger.warning("refusing signal for %s: %s", context.symbol, refused)
        return await self._reject(
            delivery, transition, "UNTRADABLE_POOL", refused, close_executed=close_executed
        )

    async def _refuse_halves(
        self, delivery: Delivery, transition: PositionTransition, reason: str, refused: str
    ) -> ProcessSignalResult:
        """A delivery whose payload does not say what to run, or says something
        the signal contradicts. Never defaulted and never guessed: an order for
        real money is not placed on a guess. ERROR, because it is a defect in
        what ``FanOutSignal`` enqueued and retrying cannot change the payload, so
        the signal ends ``REJECTED`` instead of the job retrying until it exhausts."""
        logger.error("refusing delivery, %s", refused)
        return await self._reject(delivery, transition, reason, refused)

    async def _hold_back_for_opening(
        self,
        context: SignalContext,
        transition: PositionTransition,
        delivery: Delivery,
        halves: DeliveryHalves,
        poll: int,
        allocation_id: UUID,
    ) -> ProcessSignalResult | None:
        """``None`` when the close may run. While its opening is in flight the next
        poll is seeded, for the job handler's commit to make durable, and the result
        says ``waiting``. An opening that ended with nothing booked has nothing to
        close, and one past its bound ends with an ERROR: its order may still fill, and
        only a human can tell."""
        step = await self._close_after_open.step(delivery.user_id, allocation_id)
        if step is CloseStep.PROCEED:
            return None
        if step is CloseStep.WAIT:
            await self._close_after_open.seed(delivery.delivery_id, halves, poll + 1)
            logger.info(
                "delivery %s waits for the opening of allocation %s (poll %d)",
                delivery.delivery_id,
                allocation_id,
                poll,
            )
            return ProcessSignalResult(transition.kind.value, allocation_id, False, waiting=True)

        tail = ", and the new side was not opened" if halves is DeliveryHalves.BOTH else ""
        if step is CloseStep.NOTHING_OPENED:
            refused = (
                f"signal {delivery.signal_id} asks to {transition.kind.value} {context.symbol} "
                f"for allocation {allocation_id}, but the opening was never placed; nothing "
                f"was closed{tail}"
            )
            logger.warning("%s", refused)
            return await self._reject(delivery, transition, "NO_POSITION_TO_CLOSE", refused)
        refused = (
            f"signal {delivery.signal_id} asks to {transition.kind.value} {context.symbol} "
            f"for allocation {allocation_id}, whose opening is still in flight past the "
            f"bound; nothing was closed{tail}. Check the venue: the order may have filled"
        )
        logger.error("%s", refused)
        return await self._reject(delivery, transition, "CONTINUATION_TIMED_OUT", refused)

    async def _reject(
        self,
        delivery: Delivery,
        transition: PositionTransition,
        reason: str,
        refused: str,
        *,
        close_executed: bool = False,
        safety_event: NewSafetyEvent | None = None,
    ) -> ProcessSignalResult:
        """The one place a refusal (rows 1-7 of design.md § B) becomes a
        durable outcome: the DELIVERY ends ``REJECTED`` with ``reason`` and the
        human message already logged for it (C.7: its own row, not the signal's).

        Same-commit rule (design.md § C): none of these refusals has a
        commit of its own today, since nothing else is written on these
        paths, so the outcome write is staged on the run's session and
        committed right here, before the result is returned. Never
        ``PROCESSED``.

        ``close_executed`` is decision 26's REVERSE rule: when the refused
        half is the OPEN of a REVERSE whose close already executed, the
        detail says so, so the status column and its detail together tell a
        REVERSE that ended flat from a signal that did nothing at all. The
        returned ``refused`` text stays exactly what was logged."""
        detail = refused
        if close_executed:
            detail = (
                f"{refused}; the close half of this REVERSE already executed, so the "
                "position is flat rather than flipped"
            )
        await self._outcomes.record(delivery.delivery_id, SignalOutcome.rejected(reason, detail))
        if safety_event is not None:
            # Staged after the outcome, so the delivery's row lock is already held and the
            # event rides the same commit: it exists exactly when the refusal does.
            await self._safety_events.record(safety_event)
        await self._commit.commit()
        # The refusal's own WARNING names the signal (its text is the stored
        # detail, kept verbatim); this names whose delivery it ended, since one
        # signal has one delivery per subscriber.
        logger.info(
            "delivery %s of signal %s ended REJECTED (%s)",
            delivery.delivery_id,
            delivery.signal_id,
            reason,
        )
        return ProcessSignalResult(transition.kind.value, None, False, refused=refused)

    async def _note_unexecuted_tail(
        self,
        delivery: Delivery,
        context: SignalContext,
        transition: PositionTransition,
        result: ProcessSignalResult,
    ) -> ProcessSignalResult:
        """A transition declaring more than one effect had only its first one
        executed.

        Today that is a reverse, and one blocker on its second half remains.
        It is no longer the venue: the futures adapter holds either side, and
        a short opens and closes in the base currency like a long. What is
        left is capital -- the close's proceeds are not spendable until that
        order fills AND the balance snapshot refreshes, and allocation reads
        the snapshot rather than the exchange, on purpose, because a remote
        read inside the pool's advisory lock would serialize every allocation
        behind exchange latency.

        So this is a SCHEDULING gap, not a venue gap, and it needs a second
        job that runs after settlement rather than a retry: retrying here
        would re-run a close that already succeeded.

        The position therefore ends flat rather than flipped. That is a
        defensible state, since the prior exposure is genuinely gone, but it
        is not what the signal asked for, so it is reported rather than
        swallowed.

        **Row 18 (decision 26, design.md § E).** The close half was placed
        (``result.executed``) and its commit already moved the signal to
        ``PROCESSING``; the open half can never run, because spot cannot
        hold the new short. So the signal ends ``REJECTED``
        ``REVERSE_NEW_SIDE_UNHOLDABLE``, written here after the close and
        committed by this handler -- a commit of its own, since the close's
        commits are behind us. Nothing is written when the close was itself
        refused or never ran (``executed`` is False): ``ClosePosition``
        already ended the signal with the CLOSE's code, and a second,
        different outcome would only be a warning against a terminal row.
        """
        tail = transition.effects[1].value
        refused = (
            f"only the {transition.effects[0].value} half of this "
            f"{transition.kind.value} ran; the {tail} half needs capital the "
            "close has not settled yet, so the position is flat rather than "
            "flipped"
        )
        logger.warning(
            "partial %s on %s: %s", transition.kind.value, context.symbol, refused
        )
        if result.executed:
            detail = (
                f"{refused}; the close was submitted and spot cannot hold the new short"
            )
            await self._outcomes.record(
                delivery.delivery_id,
                SignalOutcome.rejected("REVERSE_NEW_SIDE_UNHOLDABLE", detail),
            )
            await self._commit.commit()
        return replace(result, refused=refused)


def _parse_halves(raw: object) -> DeliveryHalves | None:
    """The payload's ``halves`` as a value, or ``None`` when it is absent or not
    one of the three ``FanOutSignal`` writes."""
    if not isinstance(raw, str):
        return None
    try:
        return DeliveryHalves(raw)
    except ValueError:
        return None


def _prior_of(context: SignalContext) -> Decimal:
    """``PositionTransition.classify`` treats an absent prior as zero, and the
    releasing side is only ever asked for when the prior was non-zero."""
    return (
        context.prior_position_size
        if context.prior_position_size is not None
        else Decimal("0")
    )
