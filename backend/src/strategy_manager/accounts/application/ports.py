"""Ports (Protocols) owned by ``accounts``. Consumer declares the port,
provider owns the adapter — ``main.py`` binds them together.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from strategy_manager.accounts.domain.exchange_credential import (
    CredentialHint,
    CredentialIdentity,
    ExchangeCredential,
    KeyFacts,
)
from strategy_manager.accounts.domain.key_policy import PermissionSnapshot

PoolKey = tuple[str, str, str]
"""A pool's identity: ``(exchange, venue, settlement_currency)``."""


@dataclass(frozen=True, slots=True)
class PoolFunds:
    """The two figures a pool is judged by, in its settlement currency.

    ``total`` is what the pool holds, committed or not. It is the base a
    strategy's ``allocation_percent`` is applied to, so three strategies at
    30% each ask for the same amount whether or not the others already hold
    positions (owner decision 2026-09-15).

    ``available`` is what is still free to commit. It caps every grant.

    Two figures because they answer different questions. Sizing from
    ``available`` made the same configuration open different sizes depending
    on whether a balance sync happened to run between two signals.
    """

    total: Decimal
    available: Decimal


class BalanceSourcePort(Protocol):
    """Reads a pool's funds from the exchange or a stand-in.
    Implementations MUST be local (DB or in-memory) — a synchronous remote
    call here would run inside the advisory lock once consumed by
    ``allocation.application.PoolBalancePort`` (design.md § Interfaces).

    The pool is ``user_id``'s pool on that market (multi-user design AD8):
    another user's pool on the same market is never read."""

    async def read_balance(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> PoolFunds: ...


@dataclass(frozen=True, slots=True)
class PoolBalanceReading:
    """One pool's balance as the exchange reported it.

    ``total`` excludes unrealized PnL: sizing on paper gains would grow the
    next position out of money that has not been realized.

    ``observed_at`` is the moment of the reading, not of the write. Freshness
    is judged against this field, so it must never be back-filled with a
    persistence timestamp.
    """

    exchange: str
    venue: str
    settlement_currency: str
    total: Decimal
    available: Decimal
    observed_at: datetime


class ExchangeBalanceReaderPort(Protocol):
    """Reads live balances for the configured pools from the exchange.

    REMOTE by nature. This is the port ``BalanceSourcePort`` refuses to be:
    it must only ever be called from a background job, never from the
    allocation path, and never while a pool advisory lock is held.
    """

    async def read(self, pools: Sequence[PoolKey]) -> list[PoolBalanceReading]: ...


class BalanceSnapshotWriterPort(Protocol):
    """Persists readings so the allocation path can read them locally, each one
    as the snapshot of ``user_id``'s pool on the reading's market."""

    async def upsert(self, user_id: UUID, readings: Sequence[PoolBalanceReading]) -> None: ...


class BalanceSnapshotAgePort(Protocol):
    """Reads how old a pool's last stored snapshot is, WITHOUT the freshness
    refusal ``BalanceSourcePort.read_balance`` applies -- used by
    ``RefreshPoolBalance`` (application/accounts) to decide FALLBACK vs
    UNAVAILABLE after an on-demand refresh fails (design.md § S3).

    ``None`` means no snapshot has ever been synced for the pool -- there is
    nothing to fall back to, so this always resolves to UNAVAILABLE regardless
    of the fallback bound. The pool is ``user_id``'s.
    """

    async def age_seconds(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> float | None: ...


class CommitPort(Protocol):
    """The transaction boundary a use case closes when its work is done."""

    async def commit(self) -> None: ...


class CredentialVaultPort(Protocol):
    """Decrypts exchange API credentials at the moment of use.

    ``load`` returns a live secret and must only ever be called on the worker,
    immediately before signing (CLAUDE.md rule 8). Anything that merely needs
    to display or enumerate credentials calls ``hints`` instead.

    Every call names the user whose key it reads (multi-user design AD8): one
    user's key is never opened or listed for another, even on the same
    exchange.
    """

    async def load(self, user_id: UUID, exchange: str) -> ExchangeCredential: ...

    async def hints(self, user_id: UUID) -> list[CredentialHint]: ...


class CredentialWriterPort(Protocol):
    """Stores a credential and makes it ``user_id``'s active one for its
    exchange, superseding only THAT user's previous active key (AD8).

    Deliberately has NO ``load``: the save path seals and never opens. Only the
    worker decrypts, at signing time (CLAUDE.md rule 8, decision 5). Raises
    ``ConcurrentCredentialSave`` when another save by the same user for the same
    exchange won the race, and ``ExchangeAccountTaken`` when another user holds an
    active key for the same exchange account (``identity`` names it; ``None``
    stores a key with nothing to compare, as one saved before the rule).
    """

    async def store(
        self,
        user_id: UUID,
        credential: ExchangeCredential,
        facts: KeyFacts,
        identity: CredentialIdentity | None = None,
    ) -> CredentialHint: ...


class KeyFingerprintPort(Protocol):
    """A keyed hash of an API key, the same key always giving the same answer and
    nothing in it giving the key back."""

    def fingerprint(self, api_key: str) -> str: ...


class CapitalPoolWriterPort(Protocol):
    """Switches a pool on or off. It is NOT a management surface: nothing on the
    API calls it directly, and neither method takes a pool identity.

    The exchange is the only input. Which pool that means, and the
    ``min_order_size`` a row created from scratch starts with, come from
    ``KNOWN_FUTURES_POOLS`` (owner decision 21), never from a request body. An
    exchange that constant does not name raises; there is no fallback pool.

    Both write through the caller's session, so they commit with the caller's
    transaction and roll back with it.

    The pool is ``user_id``'s (multi-user design AD8): another user's pool on the
    same market is never created, flipped or read.
    """

    async def enable(self, user_id: UUID, exchange: str) -> bool:
        """Makes the exchange's pool enabled, creating the row when it does not
        exist. An existing row's ``min_order_size`` is never touched. Returns
        ``True`` when this call changed something (row inserted, or flipped from
        disabled) and ``False`` when the pool was already enabled."""
        ...

    async def disable(self, user_id: UUID, exchange: str) -> bool:
        """Flips only an existing row to disabled; a missing row is not created.
        Returns ``True`` when an enabled row was flipped."""
        ...


class KeyInspectorPort(Protocol):
    """Asks a venue what a candidate key is allowed to do, before it is stored.

    GET-only by contract: an inspector never places an order and never changes
    a setting. It runs the live read (rule 8a) and returns only the derived
    ``PermissionSnapshot``, never the venue's payload.

    Raises ``KeyRejected`` when the venue refuses the key and
    ``VenueUnreachable`` when it could not be asked. The candidate credential
    is passed in because it is not stored yet; nothing here decrypts a vault
    row.
    """

    async def inspect(self, credential: ExchangeCredential) -> PermissionSnapshot: ...


class KeyInspectorRegistryPort(Protocol):
    """Selects the inspector for an exchange. An unserved exchange raises; there
    is no fallback."""

    def for_exchange(self, exchange: str) -> KeyInspectorPort: ...


@dataclass(frozen=True, slots=True)
class EnabledStrategy:
    """A strategy still switched on in a pool, named so the owner knows which
    one to disable."""

    id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class PoolExposure:
    """Everything that stops a pool's key from being deleted (owner decision 22).

    Pool-wide: it covers EVERY strategy bound to the pool, never one. Any field
    non-empty means deleting the key now could strand a position with no key
    left to close it, or let a reservation be filled with no key behind it.

    ``symbols``/``allocations`` come from the ledger: a non-zero net base PER
    ALLOCATION, merged across every spelling a market wears.
    ``live_reservations`` is PENDING/SUBMITTED with ``terminal_at`` NULL, a
    superset of the allocator's own "unexpired" reading, because a row past its
    TTL that the sweeper has not reached still holds capital.
    ``in_flight_attempts`` is a SUBMITTED execution attempt, opening or closing.
    ``open_discrepancies`` is the symbols of the pool's reconciliation
    discrepancies still unresolved, OBSERVED or CONFIRMED (owner decision 70): a
    position the venue holds and the ledger does not would be left with no key
    to close it.
    """

    enabled_strategies: tuple[EnabledStrategy, ...]
    symbols: frozenset[str]
    allocations: tuple[UUID, ...]
    live_reservations: tuple[UUID, ...]
    in_flight_attempts: tuple[UUID, ...]
    open_discrepancies: frozenset[str]

    def is_empty(self) -> bool:
        return not (
            self.enabled_strategies
            or self.symbols
            or self.allocations
            or self.live_reservations
            or self.in_flight_attempts
            or self.open_discrepancies
        )


class PoolExposurePort(Protocol):
    """Widens ``StrategyExposurePort`` from one strategy to every strategy bound
    to the pool. Implemented by
    ``accounts.infrastructure.pool_exposure_adapter.PoolExposureAdapter``.

    ``user_id`` is the user whose key is being deleted (multi-user design AD8):
    the live reservations read are that user's only. The other reads are not
    scoped yet (their tables gain their owner in later units of PR B)."""

    async def exposure(self, user_id: UUID, pool: PoolKey) -> PoolExposure: ...


class PoolLockPort(Protocol):
    """Takes EXACTLY the advisory lock ``AllocateCapital`` and ``ArchiveStrategy``
    take for this pool (``pg_advisory_xact_lock``, released by commit or
    rollback). Implemented by ``strategies.infrastructure.pool_lock_adapter
    .PoolLockAdapter``, which derives the key through ``LockKey.from_pool_key``."""

    async def acquire(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> None: ...


class RealExposurePort(Protocol):
    """What this user holds that is real on the exchange, as the symbols it is held
    on: the one definition of real, ``SqlAlchemyLiveExposure``. A simulated position
    is not in it, because closing one needs no key."""

    async def symbols_on(self, user_id: UUID, exchange: str) -> Sequence[str]: ...


@dataclass(frozen=True, slots=True)
class ActiveCredential:
    """What is left to say about a key that is about to be deleted. Never the key
    or the secret: the last four characters are all the log and the owner see."""

    exchange: str
    label: str
    last4: str


class CredentialRevokerPort(Protocol):
    """Deactivates a user's active credential on an exchange, keeping the row
    (rotation history is retained, decision 22). It has no ``load``: it never
    opens a secret. Another user's key on the same exchange is never locked or
    deactivated (multi-user design AD8)."""

    async def lock_active(self, user_id: UUID, exchange: str) -> ActiveCredential | None:
        """``SELECT ... FOR UPDATE`` of ``user_id``'s active row on the exchange.
        ``None`` when there is none."""
        ...

    async def deactivate(self, user_id: UUID, exchange: str) -> None:
        """Marks ``user_id``'s active row inactive. The row is kept."""
        ...
