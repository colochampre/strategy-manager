"""Ports (Protocols) owned by ``strategies``. Consumer declares the port,
provider owns the adapter — ``main.py`` binds them together.
"""

from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Protocol
from uuid import UUID

from strategy_manager.shared.domain.errors import DomainError
from strategy_manager.shared.domain.leverage import Leverage
from strategy_manager.shared.domain.money import Currency, Exchange, Venue
from strategy_manager.strategies.domain.enablement import EnablementEvent
from strategy_manager.strategies.domain.strategy import AllocationPercent, Strategy

# ``(exchange, venue, settlement_currency)`` — mirrors
# ``signals.application.ports.PoolKey``/``reconciliation``'s own alias
# exactly, redeclared here rather than imported so ``strategies`` never
# reaches across another module's boundary for a bare type alias (the same
# convention every other consumer of a pool triple already follows).
PoolKey = tuple[str, str, str]


# The history kinds that are reported but never refuse a delete (migrations 0028,
# 0031 and 0038).
_NEVER_BLOCKING = frozenset({"enablement_events", "subscriptions", "invite_codes"})


class StrategyRepositoryPort(Protocol):
    """Read-through lookup and explicit-id registration. ``insert`` MUST be
    given a ``Strategy`` whose ``id`` was already set explicitly by the
    caller — this port never generates one (design.md § "strategy_id derives
    from signal_type")."""

    async def get_by_id(self, strategy_id: UUID) -> Strategy | None: ...
    async def insert(
        self, strategy: Strategy, webhook_secret_hash: str, secret_last4: str
    ) -> None:
        """Stores the strategy with the SHA-256 hex of its webhook secret and the
        secret's last four characters. Both are arguments and not fields of
        ``Strategy`` on purpose: no read of a strategy ever carries them, so no view
        built from one can leak them."""
        ...

    async def replace_webhook_secret(
        self, strategy_id: UUID, webhook_secret_hash: str, secret_last4: str
    ) -> None:
        """Replaces the stored hash and last four together, flushed and not committed.
        The caller holds the row lock (``get_by_id_for_update``). Raises ``LookupError``
        for no such row."""
        ...

    async def list_all(self, include_archived: bool = False) -> list[Strategy]:
        """Ordered by name. Excludes archived strategies unless
        ``include_archived=True`` (spec: strategy-lifecycle § "Strategy
        Listing Excludes Archived By Default")."""
        ...

    async def get_by_id_for_update(self, strategy_id: UUID) -> Strategy | None:
        """Same as ``get_by_id``, but takes a row lock (``SELECT ... FOR
        UPDATE``) for the caller's transaction. ``UpdateStrategy`` is the
        only consumer: two concurrent toggles of the SAME strategy must not
        both read the pre-toggle ``enabled`` value and both append an
        enablement event (design.md § 9; tasks.md 2d.3) — the second
        transaction blocks here until the first commits, then re-reads the
        already-changed value and writes no event of its own.
        """
        ...

    async def update(self, strategy: Strategy) -> None:
        """Writes the mutable fields of an already-registered strategy.

        ``exchange``, ``venue`` and ``settlement_currency`` are NOT among
        them — see ``UpdateStrategy`` for why moving a strategy between pools
        is not an edit.
        """
        ...

    async def delete(self, strategy_id: UUID) -> None:
        """Removes the ``strategies`` row with one ``DELETE`` statement, flushed
        but NOT committed. A foreign key that still points at the row refuses it
        in the database, and the adapter raises ``StrategyStillReferenced``
        carrying the violated constraint's NAME: the application layer never sees
        an ``IntegrityError``. ``DeleteStrategy`` is the only caller, and only
        after it has read an empty ``StrategyHistory`` under both locks."""
        ...


class StrategyStillReferenced(DomainError):
    """The database refused a ``DELETE`` of a strategy because a row still
    references it through a foreign key. Raised by the repository adapter
    (design.md addendum 9x, § B): ``DeleteStrategy`` counted nothing, so the count
    is incomplete and that is a defect, not a user error.

    ``constraint`` is the violated constraint's NAME, ``None`` when the driver
    did not report one."""

    def __init__(self, constraint: str | None) -> None:
        super().__init__(f"a foreign key still references the strategy: {constraint}")
        self.constraint = constraint


class PoolCatalogPort(Protocol):
    """Whether one user's capital pool exists and is enabled.

    Migration ``0030`` dropped the strategies' foreign key into
    ``capital_pools``, because pools now belong to users (multi-user design
    AD3), so this port is the only thing left that refuses a strategy on a pool
    that does not exist, with a message naming the pool and the pools that are
    available.

    It also catches a pool row that exists but is DISABLED. The allocation
    engine reads only enabled pools, so a strategy on a disabled one would
    register happily, accept signals, and fail to size any of them.

    Both methods answer for ``user_id``'s pools only (AD8): another user's pool
    on the same market is never an answer.
    """

    async def enabled_pools(self, user_id: UUID) -> list[tuple[Exchange, Venue, Currency]]: ...

    async def exists(self, user_id: UUID, pool: PoolKey) -> bool:
        """Whether ``pool`` is a row of ``capital_pools`` of ``user_id``, enabled
        or not.

        Only the read endpoint for available pairs asks: it must refuse a made-up
        pool BEFORE any venue is called, and a disabled pool is still answered
        (the public catalogue needs no key, and an existing strategy on a pool
        disabled later can still have its pairs edited).
        """
        ...


class AuthorHasNoDisplayName(DomainError):
    """A strategy cannot be offered to anyone until its author has chosen a name: its
    page names its author, and never by e-mail (decisions 27 and 41). So it turns
    PUBLIC or LINK, and takes an invitation code, only then."""

    def __init__(self) -> None:
        super().__init__(
            "a strategy is offered to others once its author has chosen a display name"
        )


class AuthorNamesPort(Protocol):
    async def has_display_name(self, user_id: UUID) -> bool: ...


class PlanDoorPort(Protocol):
    """The plan limit on enabling a strategy (paid-plans S3, PP.3b)."""

    async def lock_user(self, user_id: UUID) -> None:
        """The user's row ``FOR UPDATE`` until the transaction ends, so two enables of
        one author count one after the other. Taken after any pool lock and BEFORE the
        strategy row, the order ``SuspendAccount`` takes them in."""
        ...

    async def strategies_at_limit(self, user_id: UUID) -> int | None:
        """The limit when the user already has that many active strategies; ``None``
        when there is room, and for the admin, who has no limit."""
        ...


@dataclass(frozen=True, slots=True)
class ListedCode:
    """A live invitation code as its author's list shows it: never the code, only
    its id, the last four characters and when it expires (decision 41)."""

    id: UUID
    hint: str
    expires_at: datetime


class InviteCodesPort(Protocol):
    """A strategy's invitation codes (decision 41). Writes flush and never commit.

    A code is live while it is neither revoked nor redeemed and ``now`` is before its
    expiry; ``now`` is always the caller's, so the adapter reads no clock."""

    async def add(
        self,
        code_id: UUID,
        strategy_id: UUID,
        code_hash: str,
        hint: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> None: ...

    async def live(self, strategy_id: UUID, now: datetime) -> list[ListedCode]:
        """The live codes of ``strategy_id``, oldest first."""
        ...

    async def revoke_live(self, strategy_id: UUID, code_id: UUID, now: datetime) -> str | None:
        """Revokes ``code_id`` if it is a live code of ``strategy_id``, in one
        statement, and answers its hint; otherwise changes nothing and answers None."""
        ...


class AuthorSubscriptionPort(Protocol):
    """Writes the author's own subscription to a strategy just registered.

    A subscription is the only way to trade a strategy, its author included
    (multi-user design AD3), so ``RegisterStrategy`` needs one in the SAME
    transaction as the strategy row. The implementation flushes and never
    commits: the caller commits once, so a failure here leaves neither row.
    """

    async def subscribe_author(
        self, strategy: Strategy, share: AllocationPercent, leverage: Leverage
    ) -> None:
        """An ACTIVE subscription of ``strategy.author_id``, in the author's own
        pool for the strategy's market, at ``share`` and ``leverage``. Raises
        ``PoolNotAvailable`` when the author has no pool for the market."""
        ...


class PairCatalogPort(Protocol):
    """Which pairs a strategy on a capital pool may trade, according to the
    venue itself.

    Returns ``market_key`` forms (``STXUSDT``, never ``STXUSDT.P`` or
    ``STXUSDT_PERP``), the form a strategy stores its allowed pairs in.

    Raises ``PairCatalogNotServed`` when no catalogue source exists for the
    pool's exchange and venue, and ``PairCatalogUnavailable`` when the venue
    cannot be read. It never answers an empty set for either: an empty answer
    would read as "this venue lists nothing", and a stale answer would accept a
    pair on evidence that has expired.
    """

    async def available_pairs(self, pool: PoolKey) -> frozenset[str]: ...


class CommitPort(Protocol):
    """Mirrors the same narrow port every other module declares: any object
    with an async ``commit()`` satisfies it structurally."""

    async def commit(self) -> None: ...


class EnablementLogPort(Protocol):
    """Appends one OBSERVED event to the append-only enablement log
    (``strategy_enablement_events``, migration 0024). Every event this port
    writes is OBSERVED — BASELINE rows are written exclusively, once, by
    that migration itself, for strategies already enabled at deploy time
    (design.md § 9; spec: strategy-lifecycle § "Enable/Disable Event Log").

    ``occurred_at`` is supplied by the CALLER (from an injected
    ``ClockPort``), not defaulted here or left to the database's ``now()``
    — so a test driving this port with a fixed clock gets a deterministic,
    assertable timestamp instead of one it would have to re-read back.
    """

    async def append(self, strategy_id: UUID, enabled: bool, occurred_at: datetime) -> None: ...


class EnablementReaderPort(Protocol):
    """Reads one strategy's enablement events. ``DeleteStrategy`` reads them just
    before the delete, while they still exist, because its INFO line is the only
    record of when the strategy was enabled once migration 0028 deletes them with
    it. Implemented by ``SqlAlchemyEnablementLog``. Read-only."""

    async def list_for(self, strategy_id: UUID) -> list[EnablementEvent]: ...


@dataclass(frozen=True, slots=True)
class StrategyExposure:
    """What ``ArchiveStrategy`` checks before archiving (design.md § 8,
    decision 14's precondition: "disabled AND flat"). Any field non-empty
    means the strategy still holds exposure on its pool, and archiving now
    would make every future signal for it refused (decision 11) while
    nothing could ever close what is still open.

    ``symbols``/``allocations`` come from the ledger: a non-zero net base
    PER ALLOCATION (never one summed net per symbol — the multiplicity
    lesson, design.md § 8, tasks.md 2c.11), merged across every spelling a
    market wears, across EVERY market this strategy has ever touched in
    this pool, not only the ones currently on its ``allowed_pairs`` list —
    decision 15 lets a pair be delisted while a position it opened is still
    live. ``live_reservations`` is PENDING/SUBMITTED with ``terminal_at
    NULL``. ``in_flight_attempts`` is a SUBMITTED execution attempt, opening
    or closing, tied to this strategy through whichever reservation it
    belongs to.
    """

    symbols: frozenset[str]
    allocations: tuple[UUID, ...]
    live_reservations: tuple[UUID, ...]
    in_flight_attempts: tuple[UUID, ...]

    def is_empty(self) -> bool:
        return not (
            self.symbols
            or self.allocations
            or self.live_reservations
            or self.in_flight_attempts
        )


class StrategyExposurePort(Protocol):
    """Implemented by
    ``strategies.infrastructure.exposure_adapter.StrategyExposureAdapter``,
    which composes ledger ``ReadSymbolHoldings``, reservations and
    attempts, following the ``InFlightWorkAdapter`` precedent
    (design.md's component inventory)."""

    async def exposure(self, strategy_id: UUID, pool: PoolKey) -> StrategyExposure: ...


@dataclass(frozen=True, slots=True)
class StrategyHistory:
    """How many rows of each kind reference a strategy (design.md addendum
    9x, § C). ``DeleteStrategy`` deletes only when every count is zero.

    Counts are by strategy id alone, across EVERY capital pool: a strategy
    lives in one pool and cannot be moved, so a row in another pool should
    not exist, and if one does it must still block. Plain integers: nothing
    of ``signals``, ``allocation``, ``execution``, ``ledger`` or
    ``reconciliation`` appears here, so this port stays free of those modules.

    The nine kinds are the eight foreign keys into ``strategies`` plus the
    execution attempts that reach a strategy through a reservation or a
    signal. ``test_strategy_references_guard`` reads ``pg_constraint`` and
    fails when a migration adds a reference this class does not count.

    **Safety events block** (subscriber-safety SS.10): they are append-only and
    never deleted. One never exists without the signal or the reservation it
    reports, so in practice it blocks a strategy that is blocked already; the
    count keeps the foreign key from refusing a delete the check let through.

    **Enablement events are counted but never block** (owner decision 42, Q1;
    migration 0028 deletes them with their strategy). They stay a field so the
    refusal's body keeps its keys and the delete's INFO line can name how
    many went; ``blocking()`` and ``is_empty()`` leave them out. Before 0028 is
    applied the foreign key still refuses a strategy that has events: the
    database says so, and ``DeleteStrategy`` answers it as ``HAS_HISTORY``.

    **Subscriptions are the same** (owner decision 19; migration 0031 cascades
    ``fk_subscriptions_strategy``): every status is counted, none refuses. **So are
    invitation codes** (decision 41; migration 0038 cascades
    ``fk_invite_codes_strategy``): used, live, revoked or expired, none refuses.
    """

    signals: int
    reservations: int
    execution_attempts: int
    ledger_entries: int
    booking_proposals: int
    enablement_events: int
    subscriptions: int
    invite_codes: int
    safety_events: int

    def blocking(self) -> dict[str, int]:
        """The non-zero kinds that refuse a delete, in the fixed order of the
        fields. Never ``enablement_events``, ``subscriptions`` or ``invite_codes``."""
        return {
            field.name: count
            for field in fields(self)
            if field.name not in _NEVER_BLOCKING and (count := getattr(self, field.name)) > 0
        }

    def is_empty(self) -> bool:
        return not self.blocking()


class StrategyHistoryPort(Protocol):
    """Implemented by
    ``strategies.infrastructure.history_adapter.StrategyHistoryAdapter``,
    which composes one narrow count per provider repository, following the
    ``StrategyExposurePort`` precedent. Takes no pool: see ``StrategyHistory``.
    Read-only: it takes no lock and writes nothing."""

    async def history(self, strategy_id: UUID) -> StrategyHistory: ...


@dataclass(frozen=True, slots=True)
class SubscriberPool:
    """One pool that holds a live (ACTIVE or LEAVING) subscription of a strategy.

    ``pool`` is read from the capital pool's OWN row, not derived from the
    strategy's market, so the lock taken is the one ``AllocateCapital`` takes for
    that very row. ``user_id`` is the pool's owner, which ``LockKey`` folds in."""

    pool_id: int
    user_id: UUID
    pool: PoolKey


@dataclass(frozen=True, slots=True)
class SubscriberCounts:
    """How many hold an ACTIVE subscription of a strategy, and how many of those
    trade it live (decisions 10 and 30). Two numbers and nothing about anyone: no
    e-mail, no name and no amount."""

    subscribers: int
    live: int


class StrategySubscribersPort(Protocol):
    """What archive and delete need to know about a strategy's subscribers
    (multi-user tasks.md C.9). Implemented by
    ``strategies.infrastructure.subscribers_adapter.StrategySubscribersAdapter``,
    which composes the subscriptions module's own repository and its
    open-allocation read."""

    async def live_pools(self, strategy_id: UUID) -> list[SubscriberPool]:
        """The pool of every ACTIVE or LEAVING subscription of the strategy.
        Read-only and unlocked: the caller sorts, locks, and then re-reads."""
        ...

    async def holders(
        self, strategy_id: UUID, subscribers: Sequence[SubscriberPool]
    ) -> list[UUID]:
        """The subscribers (a subset of ``subscribers``, by user) that still hold
        an open allocation of the strategy: a position the ledger holds under any
        spelling of its symbol, a reservation still holding capital, or an opening
        order still in flight."""
        ...

    async def end_all(self, strategy_id: UUID, now: datetime) -> int:
        """Ends every ACTIVE or LEAVING subscription of the strategy through the
        subscription's own ``end`` transition, and returns how many. Flushed, not
        committed: the caller's commit makes it one unit with the archive."""
        ...

    async def lower_above(self, strategy_id: UUID, cap: int, now: datetime) -> int:
        """Lowers every ACTIVE subscription of the strategy whose leverage is above
        ``cap`` to ``cap``, records one event for each (the owner's notice), and
        returns how many. A seat at or below the cap, and a LEAVING one (it opens
        nothing), is left as it is. Flushed, not committed: the caller holds every
        subscriber's pool lock and the strategy row, and its commit makes the
        lowering one unit with the stop."""
        ...


class PoolLockPort(Protocol):
    """Takes EXACTLY the advisory lock ``AllocateCapital`` takes for this
    pool -- derived through the SAME ``allocation.domain.lock_key.LockKey
    .from_pool_key`` code path, never re-derived by hand (design.md § 8,
    "same key AllocateCapital takes"). A different derivation would compile
    and pass every fake-backed test while silently serializing nothing
    against a concurrent allocation -- proven only against real Postgres,
    by ``test_archive_vs_allocate_concurrency.py``.

    Implemented by ``strategies.infrastructure.pool_lock_adapter
    .PoolLockAdapter``, which wraps ``allocation.infrastructure
    .advisory_lock.PgAdvisoryLockAdapter`` directly rather than
    reimplementing the SQL.
    """

    async def acquire(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> None: ...
