"""``SaveCredential``: the one way an exchange key enters the vault.

The steps run in this order, and the order is the safety property:

1. ``check_confirmations``, BEFORE any venue call. A Binance key missing a
   confirmation, or a Bybit key carrying one, is refused and nothing is sent to
   the venue: a key that cannot be stored is not worth a signed request.
2. Inspect: the live read (rule 8a) plus the permission snapshot. A rejected key
   and an unreachable venue are different outcomes on purpose: the first is the
   owner's to fix, the second is worth retrying by hand.
3. ``evaluate_key``: pure policy over what the venue said and what the owner
   confirmed.
4. A key that cannot trade is refused while the user holds something real on the
   exchange (tasks.md A6). Saving supersedes the key that closes it, and the worker
   refuses to start on a real open allocation with no key that can trade, for every
   user. The pool lock comes first, the same one ``AllocateCapital`` takes, then the
   read, and the store stays inside it: an opening either committed before the read
   or finds this key when it takes the lock. After the venue call, because a lock is
   never held across exchange latency. A key that can trade skips this step: nothing
   it supersedes leaves a position without a key.
5. Store with supersede, and with the key's identity (account-uniqueness S2): the
   fingerprint of the key and, where the venue named it, the account the key
   belongs to. Another user's active key for the same exchange account refuses it
   as ``EXCHANGE_ACCOUNT_TAKEN``; the same user's re-save or rotation supersedes
   their own row first and never collides. ``validated_at`` and each confirmation's timestamp are
   stamped from the clock in ONE reading, so they are the same instant and
   ``evaluate_key`` stays pure. A rotation deactivates the previous row and
   keeps it; nothing about the previous key is inherited.
6. Enable the exchange's one futures pool (decision 21), in the SAME transaction
   and only once the store succeeded. ``KNOWN_FUTURES_POOLS`` names the pool;
   an existing row's ``min_order_size`` is never touched. A refusal, a venue
   failure or a lost race never reaches this step, so the pool stays as it was.
7. Commit.

The result is typed. ``Saved`` carries the last four characters and the facts
recorded; ``SaveRefused`` carries the outcome, a detail that names tokens or
fields (never a payload or a secret) and, for a missing confirmation, which.

Nothing here decrypts: ``CredentialWriterPort`` has no ``load`` (rule 8).

Logging asks "what fails here without a single log line?". A refusal is one
WARNING naming the exchange and the outcome. An unreachable venue is a WARNING
too, not an ERROR: it is a save attempt the owner retries by hand, and nothing
was stored. A save is one INFO with the exchange and the last four characters; one that
also switched a pool on adds a second INFO naming the exchange and the pool.
No line ever carries a key, a secret or a venue payload.
"""

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from strategy_manager.accounts.application.ports import (
    CapitalPoolWriterPort,
    CommitPort,
    CredentialWriterPort,
    KeyFingerprintPort,
    KeyInspectorRegistryPort,
    PoolLockPort,
    RealExposurePort,
)
from strategy_manager.accounts.domain.errors import (
    AccountDeleted,
    ConcurrentCredentialSave,
    ExchangeAccountTaken,
    KeyRejected,
    VenueUnreachable,
)
from strategy_manager.accounts.domain.exchange_credential import (
    CredentialIdentity,
    ExchangeCredential,
    FactSource,
    KeyFacts,
)
from strategy_manager.accounts.domain.key_policy import (
    KeyAccepted,
    KeyRefused,
    OwnerConfirmations,
    PermissionSnapshot,
    check_confirmations,
    evaluate_key,
)
from strategy_manager.accounts.domain.known_pools import known_pool_for
from strategy_manager.shared.application.ports import ClockPort

logger = logging.getLogger(__name__)


class SaveOutcome(StrEnum):
    SAVED = "SAVED"
    KEY_REJECTED = "KEY_REJECTED"
    VENUE_UNREACHABLE = "VENUE_UNREACHABLE"
    WITHDRAW_PERMISSION = "WITHDRAW_PERMISSION"
    PERMISSIONS_UNAVAILABLE = "PERMISSIONS_UNAVAILABLE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_NOT_APPLICABLE = "CONFIRMATION_NOT_APPLICABLE"
    CONCURRENT_SAVE = "CONCURRENT_SAVE"
    EXCHANGE_HOLDS_REAL_EXPOSURE = "EXCHANGE_HOLDS_REAL_EXPOSURE"
    ACCOUNT_DELETED = "ACCOUNT_DELETED"
    EXCHANGE_ACCOUNT_TAKEN = "EXCHANGE_ACCOUNT_TAKEN"


@dataclass(frozen=True, slots=True)
class Saved:
    """The key is stored and active. ``warnings`` is ``("READ_ONLY_KEY",)`` for
    a read-only Bybit key (decision 18); "not verified" is state, not a warning."""

    last4: str
    facts: KeyFacts
    warnings: tuple[str, ...]
    outcome: SaveOutcome = field(default=SaveOutcome.SAVED, init=False)


@dataclass(frozen=True, slots=True)
class SaveRefused:
    """Nothing was stored. ``detail`` names tokens or fields, never a payload;
    ``missing`` names the absent confirmations for ``CONFIRMATION_REQUIRED``."""

    outcome: SaveOutcome
    detail: str
    missing: tuple[str, ...] = ()


SaveResult = Saved | SaveRefused


class SaveCredential:
    def __init__(
        self,
        inspectors: KeyInspectorRegistryPort,
        writer: CredentialWriterPort,
        pools: CapitalPoolWriterPort,
        commit: CommitPort,
        clock: ClockPort,
        pool_lock: PoolLockPort,
        exposure: RealExposurePort,
        *,
        fingerprinter: KeyFingerprintPort,
    ) -> None:
        self._inspectors = inspectors
        self._writer = writer
        self._pools = pools
        self._commit = commit
        self._clock = clock
        self._pool_lock = pool_lock
        self._exposure = exposure
        self._fingerprinter = fingerprinter

    async def execute(
        self,
        user_id: UUID,
        credential: ExchangeCredential,
        confirmations: OwnerConfirmations,
    ) -> SaveResult:
        """``user_id`` is the signed-in user saving the key, and the whole save
        is scoped to it (multi-user design AD8): the key becomes THAT user's
        active key on the exchange, superseding only that user's previous one,
        and the pool switched on is that user's pool. Another user's key and
        pool on the same exchange are never touched."""
        exchange = credential.exchange

        premature = check_confirmations(exchange, confirmations)
        if premature is not None:
            return self._refused(exchange, premature)

        try:
            snapshot = await self._inspectors.for_exchange(exchange).inspect(credential)
        except KeyRejected as exc:
            return self._refused_with(exchange, SaveOutcome.KEY_REJECTED, str(exc))
        except VenueUnreachable as exc:
            return self._refused_with(exchange, SaveOutcome.VENUE_UNREACHABLE, str(exc))

        verdict = evaluate_key(exchange, snapshot, confirmations)
        if isinstance(verdict, KeyRefused):
            return self._refused(exchange, verdict)

        if not verdict.trade_capable:
            pool = known_pool_for(exchange)
            await self._pool_lock.acquire(
                user_id, exchange, pool.venue.value, pool.settlement_currency.value
            )
            held = await self._exposure.symbols_on(user_id, exchange)
            if held:
                return self._refused_with(
                    exchange,
                    SaveOutcome.EXCHANGE_HOLDS_REAL_EXPOSURE,
                    f"this key cannot trade and {exchange} holds real exposure on "
                    f"{sorted(held)}; it could not close them",
                )

        facts = self._stamp(verdict)
        try:
            await self._writer.store(
                user_id, credential, facts, self._identity_of(credential, snapshot)
            )
        except ConcurrentCredentialSave as exc:
            return self._refused_with(exchange, SaveOutcome.CONCURRENT_SAVE, str(exc))
        except ExchangeAccountTaken:
            return self._refused_with(
                exchange,
                SaveOutcome.EXCHANGE_ACCOUNT_TAKEN,
                f"another user already holds this {exchange} account; nothing was stored",
            )
        except AccountDeleted as exc:
            return self._refused_with(exchange, SaveOutcome.ACCOUNT_DELETED, str(exc))
        # Decision 21: the same transaction as the credential, after it. Nothing
        # above reaches here on a refusal, a venue failure or a lost race, so a
        # pool is only ever switched on for a key that was stored.
        pool_switched_on = await self._pools.enable(user_id, exchange)
        await self._commit.commit()

        logger.info("saved %s credential (key ending %s)", exchange, credential.last4)
        if pool_switched_on:
            pool = known_pool_for(exchange)
            logger.info(
                "enabled the %s pool %s/%s by saving its first usable key",
                exchange,
                pool.venue.value,
                pool.settlement_currency.value,
            )
        return Saved(last4=credential.last4, facts=facts, warnings=verdict.warnings)

    def _identity_of(
        self, credential: ExchangeCredential, snapshot: PermissionSnapshot
    ) -> CredentialIdentity:
        """What the vault compares across users (S2): the key's fingerprint and,
        where the venue named it, the account the key belongs to. Every save has
        one: a fingerprinter is required, because a key saved without its
        fingerprint is compared with nobody's (D5)."""
        return CredentialIdentity(
            api_key_fingerprint=self._fingerprinter.fingerprint(credential.api_key),
            exchange_account_id=snapshot.account_id,
        )

    def _stamp(self, verdict: KeyAccepted) -> KeyFacts:
        """One clock reading for every timestamp: they are the same instant."""
        now = self._clock.now()
        return KeyFacts(
            trade_capable=verdict.trade_capable,
            trade_capability_source=verdict.trade_capability_source,
            trade_confirmed_at=(
                now if verdict.trade_capability_source is FactSource.OWNER_CONFIRMED else None
            ),
            withdraw_check=verdict.withdraw_check,
            withdraw_confirmed_at=(
                now if verdict.withdraw_check is FactSource.OWNER_CONFIRMED else None
            ),
            validated_at=now,
            internal_transfer=verdict.internal_transfer,
        )

    def _refused(self, exchange: str, refusal: KeyRefused) -> SaveRefused:
        outcome = SaveOutcome(refusal.outcome.value)
        logger.warning("refused to save %s credential: %s", exchange, outcome.value)
        return SaveRefused(outcome, refusal.detail, refusal.missing)

    def _refused_with(self, exchange: str, outcome: SaveOutcome, detail: str) -> SaveRefused:
        logger.warning("refused to save %s credential: %s", exchange, outcome.value)
        return SaveRefused(outcome, detail)
