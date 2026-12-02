"""Ports (Protocols) and consumer-owned DTOs declared by ``allocation``,
implemented by ``strategies``, ``accounts`` and ``allocation.infrastructure``
itself (design.md § Interfaces / Contracts). The consumer declares the port,
the provider owns the adapter — ``StrategyPolicyPort``/``PoolBalancePort``
were declared in slice 3 so slice 4's ``AllocateCapital`` consumes them
unchanged; ``AdvisoryLockPort``/``ReservationRepositoryPort`` are added here in
slice 4.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from strategy_manager.allocation.domain.lock_key import LockKey
from strategy_manager.allocation.domain.opposite_position import HeldSide
from strategy_manager.allocation.domain.reservation import Reservation, ReservationStatus
from strategy_manager.shared.domain.mode import Mode
from strategy_manager.shared.domain.trade_capability import TradeCapability


@dataclass(frozen=True, slots=True)
class StrategyPolicySnapshot:
    """What ``AllocateCapital`` needs to know about a strategy, decoupled
    from the ``strategies`` module's own aggregate — no provider type leaks
    across the module boundary.

    ``archived`` and ``allowed_pairs`` back the two ``signals.application.
    process_signal`` refusals added in unit 2b (design.md § 7-8): the
    allowlist gates the OPENING effect only, and an archived strategy is
    refused whatever its pool. Both default so every pre-existing caller
    that does not care about lifecycle (``AllocateCapital``'s own in-lock
    re-check, unit 2c) keeps constructing this DTO unchanged. ``name`` is
    carried only for the archived-strategy WARNING text (design.md § 8),
    which names the strategy for the owner rather than just its id.

    ``author_id`` is the strategy's author (multi-user design AD2). Until
    subscriptions exist (PR C), a signal is allocated in its author's pool: the
    balance, the pool flag and the sizing are read for that user (B.5).
    """

    strategy_id: UUID
    enabled: bool
    fill_mode: str  # 'SKIP' | 'PARTIAL'
    exchange: str
    venue: str
    settlement_currency: str
    author_id: UUID
    name: str = ""
    archived: bool = False
    allowed_pairs: frozenset[str] = frozenset()
    # Where the strategy stops its positions, as a percentage of price (D5): it caps
    # the leverage a seat may open at. Defaults to the level every old strategy got.
    stop_loss_pct: Decimal = Decimal("10")
    # The strategy's author is suspended (public-site LS9, PS.13 S4): the strategy opens
    # nothing for anyone, and its closes keep running. NOT ``enabled = false``: the sweep
    # closes at market whatever sits on a disabled strategy. Defaults to False, so a
    # policy port that does not fill it fails SILENTLY: ``AuthorStandingPolicy`` is what
    # fills it, and ``tests/signals/infrastructure/test_suspension_integration.py`` pins its wiring.
    author_suspended: bool = False
    # The strategy is active but ranks past its author's plan (paid-plans PP.3b, S4): it
    # opens nothing for anyone, and its closes keep running. Defaults to False, so a policy
    # port that does not fill it fails SILENTLY: ``PlanStandingPolicy`` is what fills it,
    # and ``tests/signals/infrastructure/test_out_of_plan_integration.py`` pins its wiring.
    strategy_out_of_plan: bool = False


@dataclass(frozen=True, slots=True)
class PoolBalance:
    """What ``AllocateCapital`` needs to know about a pool's current state.

    ``total`` is the sizing base for ``allocation_percent``; ``available``
    is the ceiling on what may be granted. Mixing them up either compounds
    sizes as positions open or grants capital that is already committed.
    """

    total: Decimal
    available: Decimal
    min_order_size: Decimal


@dataclass(frozen=True, slots=True)
class SizingSnapshot:
    """The last balance a pool was synced to, as a DISPLAY needs it: the TOTAL
    (the base a share is sized from), when the exchange reported it, and whether
    that is older than the allocator's own limit. There is no ``available`` here,
    because nothing a preview shows may be computed from it."""

    total: Decimal
    observed_at: datetime
    stale: bool


@dataclass(frozen=True, slots=True)
class PoolSizing:
    """What ``PreviewShare`` needs to know about one pool: its minimum order and,
    when something has synced it, its snapshot. ``snapshot`` is ``None`` for a pool
    nothing has synced, which is not a balance of zero."""

    min_order_size: Decimal
    snapshot: SizingSnapshot | None


class StrategyPolicyPort(Protocol):
    async def policy_for(self, strategy_id: UUID) -> StrategyPolicySnapshot: ...


class PoolSizingPort(Protocol):
    """Reads a pool's minimum order and its latest snapshot FOR DISPLAY (the share
    preview). Read-only by its shape -- it has no write -- and MUST take no lock.

    It is not ``PoolBalancePort``: that one refuses a stale snapshot, which is right
    for sizing a trade and wrong for a figure that must be shown and marked stale.
    A pool with no row answers ``None``; a pool with a row and no snapshot answers
    a ``PoolSizing`` whose ``snapshot`` is ``None``.

    The pool is ``user_id``'s (multi-user design AD8)."""

    async def read(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> PoolSizing | None: ...


class PoolBalancePort(Protocol):
    """Implementations MUST be local (DB or in-memory). A synchronous remote
    call here would run inside the advisory lock (design.md § Interfaces).

    The pool is ``user_id``'s (multi-user design AD8): another user's pool on the
    same market is never read."""

    async def read(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> PoolBalance: ...


class PoolStatusPort(Protocol):
    """Reads whether a capital pool has been DISABLED, from committed state.

    ``AllocateCapital`` calls it inside the advisory lock, right where it
    re-reads the strategy policy: ``DeleteCredential`` disables the pool under
    that same lock, so an allocation that waited for it must observe the
    committed flag rather than a value read before the wait.

    MUST be a plain read with no row lock: a waiting allocation must not hold
    a lock the delete needs (lock order: advisory first, then row locks).
    A pool with no row is NOT reported disabled -- that misconfiguration keeps
    failing loudly through ``PoolBalancePort`` as it always has.

    The pool is ``user_id``'s (multi-user design AD8)."""

    async def is_disabled(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> bool: ...


class UserModePort(Protocol):
    """The mode an opening runs in for ``user_id``: ``LIVE`` only with the brake
    off and the user ``LIVE`` (multi-user design AD7, decisions 6 and 14).

    ``AllocateCapital`` calls it inside the pool advisory lock, before anything is
    decided or written (lock order: advisory lock first, then row locks).
    Implementations MUST read the user row ``FOR SHARE``: a flip to simulation
    takes that row ``FOR UPDATE`` after checking the user is flat, so it either
    waits for this opening to commit or lands first and this opening runs in
    simulation. Either way a real reservation never appears after the flat check
    passed. A plain read could see the mode from before the flip.

    The read is committed state of one row, never a remote call."""

    async def effective_mode(self, user_id: UUID) -> Mode: ...

    async def is_suspended_locked(self, user_id: UUID) -> bool:
        """Whether the account is suspended (public-site LS9, PS.13 S3), read on the same
        user row, ``FOR SHARE``, as ``effective_mode``. ``SuspendAccount`` takes that row
        ``FOR UPDATE``, so it either waits for this opening to commit or has landed and
        this reads it: a suspension never lands between the check and the reservation."""
        ...


class DeliverySubscriptionPort(Protocol):
    """Whether the subscription a delivery serves still takes openings: ``ACTIVE``,
    neither ``LEAVING`` nor ``ENDED`` (owner decision 4; tasks.md N1, N5, E2.2).

    ``AllocateCapital`` calls it inside the pool advisory lock. ``Leave`` and the
    archive decide under that same lock, so an opening that waited for them reads
    what they committed, and one that went first is a live reservation ``Leave``
    sees, which makes the subscription ``LEAVING``. A plain read suffices for that
    reason, and a delivery always has its subscription: migration ``0032`` made the
    link ``NOT NULL``.

    The read is committed state of one row, never a remote call."""

    async def is_active(self, delivery_id: UUID) -> bool: ...


class DeliveryPlanPort(Protocol):
    """Whether the subscription a delivery serves ranks past its subscriber's plan
    (paid-plans PP.3b, S4): it is ``ACTIVE``, to another author's strategy, and past the
    limit of the plan in force. ``AllocateCapital`` asks it inside the pool advisory
    lock, after the subscription is known active.

    A plain read of committed state, never a row lock: the pool lock comes first and row
    locks after, everywhere. The strategy's own standing rides the policy snapshot
    (``strategy_out_of_plan``), not this port."""

    async def is_out_of_plan(self, delivery_id: UUID) -> bool: ...


class TradeCapabilityPort(Protocol):
    """Whether ``user_id``'s active key on the exchange can trade, from the value
    recorded when it was saved (decisions 18 and 20).

    ``AllocateCapital`` asks inside the pool advisory lock, for a LIVE opening:
    ``DeleteCredential`` deactivates a key under that same lock, and the signal
    path's own check ran before the wait. MUST be a plain read with no row lock
    and no remote call."""

    async def capability(self, user_id: UUID, exchange: str) -> TradeCapability: ...


@dataclass(frozen=True, slots=True)
class OpeningMarket:
    """The market an opening is for, the side it opens, and what the opening's user
    already holds on that market (manual-trading MT.4, S5).

    ``holdings`` counts every strategy of the user, this opening's own included:
    - each allocation whose LIVE fills net to anything but zero, in any spelling of
      the market;
    - each LIVE reservation still PENDING or SUBMITTED whose signal is on the market,
      on the side its signal opens, so an opening in flight counts before it fills.
    A simulated position never counts: a simulated book never nets at a venue."""

    symbol: str
    long: bool
    holdings: tuple[HeldSide, ...]


class MarketHoldingsPort(Protocol):
    """``AllocateCapital`` asks inside the pool advisory lock, for a LIVE opening.
    The lock is the user's pool, which every market of the pool shares, so an
    opening that waited for it reads the reservation another one committed.

    MUST be a plain read of committed rows, with no row lock and no remote call."""

    async def opening_market(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str, signal_id: UUID
    ) -> OpeningMarket: ...


class AdvisoryLockPort(Protocol):
    """MUST run on the same session/connection as the reservation write, MUST
    be inside an open transaction, and MUST be released only by that
    transaction's commit or rollback."""

    async def acquire(self, key: LockKey) -> None: ...


class ReservationRepositoryPort(Protocol):
    """Every method names the user whose reservations it reads or writes
    (multi-user design AD8): another user's reservation on the same market is
    never returned, counted or changed, and ``insert`` writes the reservation
    as that user's, in that user's pool on its market."""

    async def find_by_signal_id(self, user_id: UUID, signal_id: UUID) -> Reservation | None: ...

    async def sum_active(
        self,
        user_id: UUID,
        exchange: str,
        venue: str,
        settlement_currency: str,
        mode: Mode,
        now: datetime,
    ) -> Decimal: ...

    async def insert(self, user_id: UUID, reservation: Reservation) -> None: ...

    async def mark(
        self, user_id: UUID, reservation_id: UUID, status: ReservationStatus, at: datetime
    ) -> None: ...


class ReservationSweepPort(Protocol):
    """Batch expiry for the sweeper (design.md § Transaction Boundaries,
    TXN-C). Separate from ``ReservationRepositoryPort`` because the sweeper
    needs none of the per-signal reads and must not be handed the ability to
    insert — a set-based UPDATE is its whole vocabulary.

    Global by design: it sweeps every user's reservations (multi-user design
    AD8), since expiry is a property of the row and the worker's housekeeping
    has no user context."""

    async def expire_due(self, now: datetime, limit: int) -> int:
        """Terminates up to ``limit`` reservations whose ``expires_at`` has
        passed and whose status still holds capital. Returns how many changed.
        MUST be idempotent: a second call over the same rows changes nothing."""
        ...


class CommitPort(Protocol):
    """The minimal capability ``AllocateCapital`` needs to finalize TXN-A.
    Deliberately narrow, mirroring ``signals.application.ports.CommitPort``,
    so any object with an async ``commit()`` (including a raw ``AsyncSession``)
    satisfies it structurally."""

    async def commit(self) -> None: ...

class SkipRecorderPort(Protocol):
    """Records, on the caller's own session, that ``AllocateCapital`` set a
    delivery aside (decision 25, design.md "Addendum: signal outcomes" § C,
    row 8; per delivery since tasks.md C.7). Declared here, consumer-side, so
    ``allocation`` never imports ``signals``;
    ``signals.infrastructure.skip_recorder.SignalSkipRecorder`` adapts it onto
    ``DeliveryOutcomePort``.

    Like ``SignalOutcomePort.record`` it stages the write and NEVER commits:
    ``AllocateCapital`` calls it immediately before the commit that makes the
    skip durable. ``reason`` is the existing ``skip_reason`` value and
    ``detail`` the human message already logged for the skip."""

    async def record_skip(self, delivery_id: UUID, reason: str, detail: str) -> None: ...
