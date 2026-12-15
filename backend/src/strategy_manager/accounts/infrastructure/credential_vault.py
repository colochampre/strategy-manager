"""Implements ``CredentialVaultPort`` over ``exchange_credentials``.

The vault is the only component that ever holds a decrypted API secret, and
it holds one for as long as the caller's signing call takes. Nothing here
returns, caches or logs a plaintext beyond that.

Storing a credential supersedes rather than overwrites: the previous row is
deactivated and kept. A rotated key that turns out to be wrong is then a row
to reactivate rather than a secret that no longer exists anywhere.
"""

from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.accounts.domain.errors import (
    AccountDeleted,
    ConcurrentCredentialSave,
    ExchangeAccountTaken,
)
from strategy_manager.accounts.domain.exchange_credential import (
    CredentialHint,
    CredentialIdentity,
    ExchangeCredential,
    FactSource,
    KeyFacts,
)
from strategy_manager.accounts.infrastructure.models import ExchangeCredentialRow
from strategy_manager.identity.infrastructure.models import UserRow
from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.crypto import (
    Envelope,
    EnvelopeCipher,
    SealedValue,
)

# The partial unique index behind "one active key per user and exchange"
# (migration 0010, made per user by 0030 under the same name). A second
# concurrent save by the same user is recognised by THIS name, never by message
# text.
ONE_ACTIVE_PER_EXCHANGE_CONSTRAINT = "ux_exchange_credentials_one_active_per_exchange"

# The two partial unique indexes behind "one user per exchange account"
# (migration 0062): an ACTIVE key's fingerprint, and a venue account id, each
# held by one row per exchange. Recognised by name, like the one above.
EXCHANGE_ACCOUNT_CONSTRAINTS = frozenset(
    {
        "ux_exchange_credentials_active_key_fingerprint",
        "ux_exchange_credentials_active_exchange_account",
    }
)

API_KEY = "api_key"
API_SECRET = "api_secret"
API_PASSPHRASE = "api_passphrase"

# The one exchange whose keys sign with a passphrase (migration 0063). Spelled as
# ``ck_exchange_credentials_passphrase_only_okx`` spells it.
PASSPHRASE_EXCHANGES = frozenset({"okx"})


class CredentialNotFound(InvariantViolation):
    """No active credential is stored for the requested exchange."""


class SqlAlchemyCredentialVault:
    """Envelope-encrypted credential storage."""

    def __init__(
        self, session: AsyncSession, cipher: EnvelopeCipher, clock: ClockPort
    ) -> None:
        self._session = session
        self._cipher = cipher
        self._clock = clock

    async def load(self, user_id: UUID, exchange: str) -> ExchangeCredential:
        """Decrypts ``user_id``'s active credential for an exchange. Another
        user's key on the same exchange is never opened, even when this user
        has none.

        Called on the worker at signing time and nowhere else.
        """
        row = await self._active_row(user_id, exchange)
        if row is None:
            raise CredentialNotFound(
                f"no active credential stored for '{exchange}' of user "
                f"{str(user_id)[:8]}; save one from the panel or with "
                f"scripts/store_{exchange}_credentials.py"
            )

        opened = self._cipher.unseal(_envelope_of(row), _context(row.id))
        return ExchangeCredential(
            exchange=row.exchange,
            label=row.label,
            api_key=opened[API_KEY],
            api_secret=opened[API_SECRET],
            api_passphrase=opened.get(API_PASSPHRASE),
        )

    async def hints(self, user_id: UUID) -> list[CredentialHint]:
        """Every active credential of ``user_id``, as much of it as may be
        shown."""
        rows = (
            await self._session.execute(
                select(ExchangeCredentialRow)
                .where(
                    ExchangeCredentialRow.user_id == user_id,
                    ExchangeCredentialRow.is_active.is_(True),
                )
                .order_by(ExchangeCredentialRow.exchange, ExchangeCredentialRow.label)
            )
        ).scalars()
        return [
            CredentialHint(
                exchange=row.exchange,
                label=row.label,
                api_key_last4=row.api_key_last4,
                facts=facts_of(row),
            )
            for row in rows
        ]

    async def store(
        self,
        user_id: UUID,
        credential: ExchangeCredential,
        facts: KeyFacts,
        identity: CredentialIdentity | None = None,
    ) -> CredentialHint:
        """Seals a credential and makes it ``user_id``'s active one for its
        exchange. Only THAT user's previous active key steps down; another
        user's key on the same exchange is never touched.

        The row id is generated here rather than by the database, because it
        is the encryption context: the ciphertexts must be bound to the row
        that will hold them, which means knowing the id before encrypting.
        """
        _refuse_wrong_branch(credential.exchange, facts)
        _refuse_wrong_passphrase(credential)

        row_id = uuid4()
        values = {API_KEY: credential.api_key, API_SECRET: credential.api_secret}
        if credential.api_passphrase is not None:
            values[API_PASSPHRASE] = credential.api_passphrase
        envelope = self._cipher.seal(values, _context(row_id))
        passphrase = envelope.values.get(API_PASSPHRASE)
        row = ExchangeCredentialRow(
            id=row_id,
            user_id=user_id,
            exchange=credential.exchange,
            label=credential.label,
            is_active=True,
            wrapped_dek=envelope.wrapped_dek,
            dek_nonce=envelope.dek_nonce,
            api_key_ciphertext=envelope.values[API_KEY].ciphertext,
            api_key_nonce=envelope.values[API_KEY].nonce,
            api_secret_ciphertext=envelope.values[API_SECRET].ciphertext,
            api_secret_nonce=envelope.values[API_SECRET].nonce,
            api_passphrase_ciphertext=passphrase.ciphertext if passphrase else None,
            api_passphrase_nonce=passphrase.nonce if passphrase else None,
            api_key_last4=credential.last4,
            trade_capable=facts.trade_capable,
            trade_capability_source=facts.trade_capability_source.value,
            trade_confirmed_at=facts.trade_confirmed_at,
            withdraw_check=facts.withdraw_check.value,
            withdraw_confirmed_at=facts.withdraw_confirmed_at,
            validated_at=facts.validated_at,
            internal_transfer=facts.internal_transfer,
            api_key_fingerprint=identity.api_key_fingerprint if identity else None,
            exchange_account_id=identity.exchange_account_id if identity else None,
        )

        await self._lock_live_owner(user_id)
        try:
            # A SAVEPOINT, so a lost race undoes its own deactivation and
            # leaves the caller's transaction usable instead of aborted.
            async with self._session.begin_nested():
                await self._deactivate_existing(user_id, credential.exchange, self._clock.now())
                self._session.add(row)
                await self._session.flush()
        except IntegrityError as error:
            name = _constraint_name(error)
            if name == ONE_ACTIVE_PER_EXCHANGE_CONSTRAINT:
                raise ConcurrentCredentialSave(
                    f"another save for {credential.exchange} was stored first"
                ) from None
            if name in EXCHANGE_ACCOUNT_CONSTRAINTS:
                # Nothing about the other holder, the key or the account id:
                # the exchange alone. ``from None`` drops the driver's text, which
                # quotes the colliding values.
                raise ExchangeAccountTaken(
                    f"another user already holds this {credential.exchange} account"
                ) from None
            raise
        return credential.hint(facts)

    async def _lock_live_owner(self, user_id: UUID) -> None:
        """The owner's row, ``FOR SHARE``, before any key row (account-deletion
        S4). ``DeleteAccount`` holds that row ``FOR UPDATE`` and then deletes the
        keys, so a save that touched a key row first took the two locks in the
        opposite order and deadlocked with it, or landed a new active key on an
        account just deleted. Taken here, the save waits for the deletion and
        then reads it."""
        deleted_at = (
            await self._session.execute(
                select(UserRow.deleted_at).where(UserRow.id == user_id).with_for_update(read=True)
            )
        ).scalar_one()
        if deleted_at is not None:
            raise AccountDeleted(f"user {user_id} deleted their account")

    async def _active_row(self, user_id: UUID, exchange: str) -> ExchangeCredentialRow | None:
        result = await self._session.execute(
            select(ExchangeCredentialRow).where(
                ExchangeCredentialRow.user_id == user_id,
                ExchangeCredentialRow.exchange == exchange,
                ExchangeCredentialRow.is_active.is_(True),
            )
        )
        return result.scalar_one_or_none()

    async def _deactivate_existing(self, user_id: UUID, exchange: str, at: datetime) -> None:
        await self._session.execute(
            update(ExchangeCredentialRow)
            .where(
                ExchangeCredentialRow.user_id == user_id,
                ExchangeCredentialRow.exchange == exchange,
                ExchangeCredentialRow.is_active.is_(True),
            )
            .values(is_active=False, updated_at=at)
        )
        # The partial unique index is checked per statement, so the old row
        # must be deactivated and flushed before the new one is inserted.
        await self._session.flush()


def refuses_exchange_account(error: IntegrityError) -> bool:
    """Whether the database refused a row because another active key already holds
    its fingerprint or its venue account id. For the backfill script, which writes
    those two columns outside ``store``."""
    return _constraint_name(error) in EXCHANGE_ACCOUNT_CONSTRAINTS


def _constraint_name(error: IntegrityError) -> str | None:
    """The violated constraint's NAME, from the driver's own error.

    asyncpg wraps its ``PostgresError`` (which carries ``constraint_name``) as
    ``__cause__`` of SQLAlchemy's DBAPI wrapper, so that is where it is read.
    Message text is never consulted: a reworded message, or another failing
    constraint whose message happens to mention this index, must not be taken
    for a lost race. Same reading as ``reconciliation``'s booking repository.
    """
    cause = error.orig.__cause__  # type: ignore[union-attr]
    return getattr(cause, "constraint_name", None)


def _refuse_wrong_branch(exchange: str, facts: KeyFacts) -> None:
    """Constraints 5 and 6, checked in code BEFORE the previous active key is
    deactivated. ``KeyFacts`` has no exchange, so it cannot see these; without
    this the failure would come at flush, after the old key stepped down."""
    sources = (facts.trade_capability_source, facts.withdraw_check)
    if exchange == "binance" and FactSource.VERIFIED in sources:
        raise InvariantViolation("a binance key cannot be recorded as VERIFIED (constraint 5)")
    if exchange == "bybit" and FactSource.OWNER_CONFIRMED in sources:
        raise InvariantViolation(
            "a bybit key cannot be recorded as OWNER_CONFIRMED (constraint 6)"
        )
    # OKX's and BingX's facts are read from the venue, as Bybit's. Checked in code
    # only: no table constraint names their branch.
    if exchange in ("okx", "bingx") and FactSource.OWNER_CONFIRMED in sources:
        raise InvariantViolation(f"an {exchange} key cannot be recorded as OWNER_CONFIRMED")


def _refuse_wrong_passphrase(credential: ExchangeCredential) -> None:
    """``ck_exchange_credentials_passphrase_only_okx``, checked in code before the
    previous active key is deactivated, for the same reason as the branch check:
    an OKX key without its passphrase cannot sign, and any other exchange's key
    has none to keep."""
    needs = credential.exchange in PASSPHRASE_EXCHANGES
    has = credential.api_passphrase is not None
    if needs and not has:
        raise InvariantViolation(f"{credential.exchange}: this key needs its passphrase")
    if has and not needs:
        raise InvariantViolation(f"{credential.exchange}: this key has no passphrase to store")


class RecordedFacts(Protocol):
    """The columns that hold what was recorded about a key. An ORM row and a
    row selected for the listing both have them, so both can be read the same
    way and neither needs the columns that hold a secret."""

    @property
    def trade_capable(self) -> bool: ...
    @property
    def trade_capability_source(self) -> str: ...
    @property
    def trade_confirmed_at(self) -> datetime | None: ...
    @property
    def withdraw_check(self) -> str: ...
    @property
    def withdraw_confirmed_at(self) -> datetime | None: ...
    @property
    def validated_at(self) -> datetime | None: ...
    @property
    def internal_transfer(self) -> bool | None: ...


def facts_of(row: RecordedFacts) -> KeyFacts:
    """The record about a key. A row the constraints let through is a row
    ``KeyFacts`` accepts; if it ever is not, that raises rather than shows."""
    return KeyFacts(
        trade_capable=row.trade_capable,
        trade_capability_source=FactSource(row.trade_capability_source),
        trade_confirmed_at=row.trade_confirmed_at,
        withdraw_check=FactSource(row.withdraw_check),
        withdraw_confirmed_at=row.withdraw_confirmed_at,
        validated_at=row.validated_at,
        internal_transfer=row.internal_transfer,
    )


def _envelope_of(row: ExchangeCredentialRow) -> Envelope:
    values = {
        API_KEY: SealedValue(row.api_key_ciphertext, row.api_key_nonce),
        API_SECRET: SealedValue(row.api_secret_ciphertext, row.api_secret_nonce),
    }
    # Both halves or neither: ck_exchange_credentials_passphrase_sealed_together.
    if row.api_passphrase_ciphertext is not None and row.api_passphrase_nonce is not None:
        values[API_PASSPHRASE] = SealedValue(
            row.api_passphrase_ciphertext, row.api_passphrase_nonce
        )
    return Envelope(wrapped_dek=row.wrapped_dek, dek_nonce=row.dek_nonce, values=values)


def _context(row_id: UUID) -> str:
    """Binds ciphertexts to their row, so a value cannot be moved between
    records without decryption failing."""
    return f"exchange_credentials/{row_id}"
