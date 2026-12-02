"""Ports (Protocols) owned by ``signals``.

Consumer declares the port, provider owns the adapter — the router (the
composition point for this module) is the only place that binds them.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Protocol
from uuid import UUID

from strategy_manager.shared.domain.errors import DomainError
from strategy_manager.shared.domain.mode import Mode
from strategy_manager.shared.domain.trade_capability import TradeCapability
from strategy_manager.signals.domain.holding import HeldAllocation
from strategy_manager.signals.domain.outcome import SignalOutcome
from strategy_manager.signals.domain.signal import WebhookSignal

PoolKey = tuple[str, str, str]
"""A pool's identity: ``(exchange, venue, settlement_currency)``. Mirrors
``accounts.application.ports.PoolKey`` and
``reconciliation.application.ports.PoolKey`` exactly but is redeclared here
rather than imported, so ``signals`` never reaches across another module's
boundary for a bare type alias."""


@dataclass(frozen=True, slots=True)
class InsertOutcome:
    """Result of an idempotent insert: which id, and whether it was new."""

    signal_id: UUID
    inserted: bool


class UnknownSignalStrategy(DomainError):
    """The alert names a strategy id that is not registered.

    Raised by ``SignalRepositoryPort.insert_or_get`` when the database refuses
    the insert on the foreign key into ``strategies``. Ingress performs no
    strategy lookup (CLAUDE.md rule 3): the foreign key the ``INSERT`` already
    carries is the check.
    """

    def __init__(self, strategy_id: UUID) -> None:
        super().__init__(f"no strategy is registered under id {strategy_id}")
        self.strategy_id = strategy_id


class StrategySecretReaderPort(Protocol):
    """Reads what authenticates a webhook alert for one strategy (multi-user
    design AD6; tasks.md D.2)."""

    async def webhook_secret_hash(self, strategy_id: UUID) -> str | None:
        """The SHA-256 hex of the strategy's webhook secret, by primary key.

        ``None`` both when no strategy has this id and when the strategy holds no
        hash. The two are the same answer on purpose: the caller must not be able
        to tell them apart, and neither can ever authenticate.
        """
        ...


class SignalRepositoryPort(Protocol):
    """Idempotent persistence: ``ON CONFLICT (strategy_id, idempotency_key)
    DO NOTHING`` semantics, resolved to the existing row on conflict."""

    async def insert_or_get(self, signal: WebhookSignal) -> InsertOutcome:
        """Insert the signal, or resolve to the existing row on a duplicate key.

        Raises ``UnknownSignalStrategy`` when ``signal.strategy_id`` is not a
        registered strategy. Every other integrity error propagates unchanged.
        The session is left in a failed transaction: the caller rolls back.
        """
        ...

    async def get_by_id(self, signal_id: UUID) -> WebhookSignal | None: ...

    async def find_prior(
        self, strategy_id: UUID, symbol: str, before: datetime
    ) -> WebhookSignal | None:
        """The most recent signal for ``(strategy_id, symbol)`` received
        strictly before ``before`` — backs the "compare against last known
        position_size" lookup ``PositionTransition`` routing needs
        (design.md § "position_size routes the signal")."""
        ...

    async def has_newer(self, strategy_id: UUID, symbol: str, received_at: datetime) -> bool:
        """Whether ``strategy_id`` has a LATER signal on this market than
        ``received_at`` — merged across every spelling ``symbol`` wears
        (``market_spellings``) — backing the continuation's abandonment
        check (design.md § S5; spec: job-queue § Continuation Abandonment,
        "a newer signal has arrived"). Strictly later: an equal timestamp is
        the same signal, not a newer one, and must not abandon anything.

        Scoped to strategy AND symbol (owner decision, this unit): a newer
        signal for the same strategy on a DIFFERENT symbol, or for a
        different strategy on the SAME symbol, must not abandon this
        continuation.
        """
        ...


class SubscriptionReservationsPort(Protocol):
    """A subscription's own reservations, as a close needs them (tasks.md C.6,
    finding b)."""

    async def latest_before(
        self,
        subscription_id: UUID,
        user_id: UUID,
        strategy_id: UUID,
        symbol: str,
        received_at: datetime,
    ) -> UUID | None:
        """The subscription's latest reservation on this strategy and this symbol
        (under every spelling of it) whose signal was received before
        ``received_at``, in any status; ``None`` when it has none. Another
        subscriber's reservation for the same signal is never returned."""
        ...


class SignalOutcomePort(Protocol):
    """Records the outcome of a SIGNAL itself -- decision 25, design.md
    "Addendum: signal outcomes" § D. Implemented by
    ``signals.infrastructure.outcome_repository.SqlAlchemySignalOutcomeAdapter``.

    Since C.7 only the STRATEGY-LEVEL refusals use it: ``FanOutSignal`` settling a
    signal that reached no delivery (archived strategy, nothing to close, nobody
    subscribed), and an exhausted ``signal.process`` job. Every outcome of work done
    for a delivery goes through ``DeliveryOutcomePort`` instead, onto that
    delivery's own row.

    ``record`` stages the write on the caller's own session, immediately
    before the specific commit that makes the decided outcome durable (the
    same-commit rule, design.md § C) -- it never commits itself, so a
    caller's rollback discards the write along with everything else in that
    unit of work.

    The terminal-state guard lives in the adapter, the one place that can
    read the current row and write the new one inside the same flushed unit
    of work without a second round trip (design.md § D): ``PROCESSED`` and
    ``REJECTED`` are never overwritten. A write against a terminal signal
    with a DIFFERENT outcome is a no-op that logs one WARNING naming the
    signal, the outcome already recorded and the one refused; an IDENTICAL
    repeat is a silent no-op. Writing ``PROCESSING`` over an existing
    ``PROCESSING`` is not a terminal write and always succeeds.
    """

    async def record(self, signal_id: UUID, outcome: SignalOutcome) -> None: ...

    async def record_unless_terminal(self, signal_id: UUID, outcome: SignalOutcome) -> None:
        """Like ``record``, but a signal that is ALREADY terminal is left
        alone SILENTLY: no write and no WARNING, whatever the outcome it
        already holds (design.md § E, PR 5c unit G).

        For the writers whose "the signal may already have ended" is the
        ordinary case rather than a bug: a continuation abandoning a REVERSE
        whose refused close already ended it ``REJECTED``
        ``CLOSE_REJECTED_BY_VENUE``, or a job that exhausted its retries after
        the signal was decided. Sending those through ``record`` would log a
        WARNING for each, and that WARNING is reserved for a genuine
        conflict: ``settle`` and ``signal.process`` keep using ``record`` and
        still warn when they contradict a recorded outcome.

        Same contract otherwise: stages on the caller's session, takes the
        row lock (fresh, ``FOR UPDATE``), never commits, raises on an unknown
        signal, and writes ``PROCESSING`` / ``PROCESSED`` / ``REJECTED`` over
        a non-terminal row exactly as ``record`` does."""
        ...


class DeliveryOutcomePort(Protocol):
    """Records the outcome of ONE DELIVERY of a signal (tasks.md C.7, finding d;
    design AD5): the row of ``signal_deliveries``, not the signal's. Two
    subscribers' deliveries of one signal each reach their own terminal outcome, and
    neither blocks nor overwrites the other. Implemented by
    ``signals.infrastructure.outcome_repository.SqlAlchemyDeliveryOutcomeAdapter``.

    The contract is ``SignalOutcomePort``'s, per delivery: ``record`` stages the write
    on the caller's session, takes the delivery's row lock (fresh, ``FOR UPDATE``),
    never commits and raises on an unknown delivery. ``PROCESSED`` and ``REJECTED``
    are never overwritten: a DIFFERENT outcome for a terminal delivery is a no-op
    that logs one WARNING naming the signal, the delivery, the outcome already
    recorded and the one refused; an IDENTICAL repeat is a silent no-op."""

    async def record(self, delivery_id: UUID, outcome: SignalOutcome) -> None: ...

    async def record_unless_terminal(self, delivery_id: UUID, outcome: SignalOutcome) -> None:
        """Like ``record``, but a delivery that is ALREADY terminal is left alone
        SILENTLY: for the writers whose "it may already have ended" is the ordinary
        case (a continuation abandoning a delivery, an exhausted job)."""
        ...


class WebhookAuthPort(Protocol):
    """Authenticates a webhook request by source IP and shared secret."""

    def authenticate(self, source_ip: str | None, provided_secret: str | None) -> bool: ...


class CommitPort(Protocol):
    """The minimal capability ``IngestSignal`` needs to finalize its
    transaction. Deliberately narrower than ``shared.UnitOfWorkPort`` so any
    object with an async ``commit()`` (including a raw ``AsyncSession``)
    satisfies it structurally, without leaking SQLAlchemy into this layer."""

    async def commit(self) -> None: ...


class SymbolHoldingsPort(Protocol):
    """Reads every strategy's currently open allocations on one market within
    one pool, merged across every spelling that market wears (design.md § S2
    "the query"). Implemented by
    ``ledger.application.read_symbol_holdings.ReadSymbolHoldings``.

    Feeds both the Existing-Position Guard (this strategy's own net, S2) and
    orphan classification (the pool's net over every strategy, S4) from the
    one query design.md says serves both -- so it is declared once here
    rather than twice.
    """

    async def symbol_holdings(
        self, user_id: UUID, pool: PoolKey, symbol: str
    ) -> list[HeldAllocation]: ...


class InFlightWorkPort(Protocol):
    """Whether the strategy has execution work in flight on this market
    within this pool -- an opening reservation still PENDING within its TTL,
    or a SUBMITTED execution attempt (opening or closing) tied to a
    reservation for this strategy (design.md § "In flight vs orphan").

    Implemented by ``signals.infrastructure.in_flight_work.InFlightWorkAdapter``,
    composing ``execution``'s and ``allocation``'s own repositories -- neither
    module owns the whole answer on its own, since attempts carry no
    ``strategy_id`` and reservations carry no ``symbol``.

    ``in_flight`` and ``submitted_closing_allocations`` read ``user_id``'s
    reservations and attempts only: the strategy author's, in whose pool the
    signal is worked (multi-user design AD8, B.5).
    """

    async def in_flight(
        self, user_id: UUID, pool: PoolKey, strategy_id: UUID, symbol: str, now: datetime
    ) -> bool: ...

    async def submitted_closing_allocations(
        self, user_id: UUID, pool: PoolKey, strategy_id: UUID, symbol: str
    ) -> list[UUID]:
        """The allocation id(s) whose closing execution attempt is currently
        SUBMITTED for this strategy and symbol -- what the rewired in-flight
        branch of ``HoldingGuard`` awaits via ``OpenAfterClose`` instead of
        raising into the queue's failure backoff (design.md § S5, amending
        S2). Empty when ``in_flight`` is True for a different reason (an
        opening attempt in flight, or a PENDING reservation with no attempt
        yet) -- there is nothing to await settling in that case, and the
        continuation re-checks from scratch on its own cadence instead.

        Implemented by
        ``signals.infrastructure.in_flight_work.InFlightWorkAdapter``.
        """
        ...


class RefreshStatus(Enum):
    """The three outcomes of an on-demand balance refresh (design.md § S3).

    FRESH: the remote read succeeded and the new snapshot was written.
    FALLBACK: the read failed but the existing snapshot is still young enough
    to size against. UNAVAILABLE: the read failed and the existing snapshot
    (or its absence) is too old to trust -- the signal must be refused.
    """

    FRESH = "FRESH"
    FALLBACK = "FALLBACK"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class RefreshOutcome:
    """``age_seconds`` is populated for FALLBACK (always) and UNAVAILABLE
    (unless the pool was never synced at all, in which case there is no age
    to report). ``reason`` carries the reader's own failure text; absent on
    FRESH, since nothing failed."""

    status: RefreshStatus
    age_seconds: float | None = None
    reason: str | None = None


class BalanceRefreshPort(Protocol):
    """On-demand balance refresh for exactly one pool, called in
    ``_handle_consumes`` after the Existing-Position Guard and before the
    sizing read -- the last remote call before the advisory lock (design.md §
    S3, "Every remote read happens before ``_lock.acquire``"). NEVER called at
    webhook ingress (CLAUDE.md rule 3).

    Implemented by ``accounts.application.refresh_pool_balance.RefreshPoolBalance``.

    The pool is ``user_id``'s (multi-user design AD8): the strategy author's.
    """

    async def refresh(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> RefreshOutcome: ...


class VenueNetPositionPort(Protocol):
    """The ONE remote read the Existing-Position Guard's divergent branch
    makes, right before orphan classification (spec: capital-allocation §
    Orphan Classification; design.md § S4) -- before the pool's advisory
    lock is ever touched, exactly like ``BalanceRefreshPort`` above.

    ``None`` means the read could not be trusted: an unserved pool, a
    transport failure, or the read's own timeout. The caller MUST treat that
    as AMBIGUOUS (``classify_orphan`` already does) -- this port NEVER
    raises out of the guard.

    Implemented by
    ``signals.infrastructure.venue_net_position.VenueNetPositionAdapter``.
    """

    async def net_position(self, pool: PoolKey, symbol: str) -> Decimal | None: ...


class CurrentModePort(Protocol):
    """The mode an opening would run in right now: what the pre-checks go by.

    MUST be a plain read, never ``FOR SHARE``: the pre-checks run ahead of the
    pool's advisory lock, and a row lock taken there would invert the lock order.
    So the answer can go stale; ``AllocateCapital`` decides the mode in the lock
    and compares it with this one."""

    async def current_mode(self, user_id: UUID) -> Mode: ...

    async def is_suspended(self, user_id: UUID) -> bool:
        """Whether the admin suspended the account (public-site LS9). The same plain,
        lock-free read as ``current_mode`` and for the same reason: ``AllocateCapital``
        asks again in the lock, so a stale answer here is refused there, never run."""
        ...


class SubscriptionPlanPort(Protocol):
    """Whether a subscription ranks past its subscriber's plan (paid-plans PP.3b, S4): it
    is ``ACTIVE``, to another author's strategy, and past the limit of the plan in force.
    The strategy's own standing rides the policy snapshot instead.

    A plain read, never a row lock: it is asked before the pool's advisory lock, and
    ``AllocateCapital`` asks again in it, so a stale answer here is refused there.

    Implemented by ``identity.infrastructure.plan_standing.SqlAlchemyPlanStanding``."""

    async def subscription_out_of_plan(self, subscription_id: UUID) -> bool: ...


class TradeCapabilityPort(Protocol):
    """Whether an exchange's active key can trade, answered from the value
    recorded when the key was saved -- never from the venue and never by
    decrypting anything, because it sits on the signal path ahead of the
    pool's advisory lock (design.md § 4a). Asked only for a live opening:
    simulation needs no key that can trade (decision 13).

    Implemented by
    ``accounts.infrastructure.trade_capability_adapter.VaultTradeCapabilityAdapter``."""

    async def capability(self, user_id: UUID, exchange: str) -> TradeCapability:
        """``user_id``'s active key on the exchange: the strategy author's, on
        the signal path (multi-user design AD8)."""
        ...
