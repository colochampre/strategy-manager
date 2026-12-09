"""``SaveCredential`` and one user per exchange account (account-uniqueness AU.2, S2, D2, D3).

Two layers, as ``test_save_credential.py``: the identity the use case hands the
vault runs against fakes; the refusal itself runs through the real vault on real
PostgreSQL, because the unique indexes are what refuse. Every key, secret and
account id is made up.
"""

import asyncio
import logging
import os
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.accounts.application.save_credential import (
    SaveCredential,
    Saved,
    SaveOutcome,
    SaveRefused,
    SaveResult,
)
from strategy_manager.accounts.domain.errors import ExchangeAccountTaken
from strategy_manager.accounts.domain.exchange_credential import CredentialIdentity, KeyFacts
from strategy_manager.accounts.domain.key_policy import PermissionSnapshot
from strategy_manager.accounts.infrastructure.capital_pool_writer import (
    SqlAlchemyCapitalPoolWriter,
)
from strategy_manager.accounts.infrastructure.credential_vault import SqlAlchemyCredentialVault
from strategy_manager.accounts.infrastructure.models import ExchangeCredentialRow
from strategy_manager.execution.infrastructure.live_exposure import SqlAlchemyLiveExposure
from strategy_manager.shared.infrastructure.crypto import (
    MASTER_KEY_BYTES,
    EnvelopeCipher,
    KeyFingerprinter,
)
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter
from tests.accounts.application.test_save_credential import Harness
from tests.accounts.fakes import (
    BOTH,
    NEITHER,
    NOW,
    RecordingInspector,
    RecordingWriter,
    TickingClock,
    binance_credential,
    bybit_credential,
    registry_for,
)
from tests.owner import OWNER_ID, seed_other_user, seed_pool

LOGGER = "strategy_manager.accounts.application.save_credential"
ACCOUNT_ONE = "900000001"
ACCOUNT_TWO = "900000002"
KEY_ONE = "IDENTITY-FAKE-KEY-0001"
KEY_TWO = "IDENTITY-FAKE-KEY-0002"
KEY_THREE = "IDENTITY-FAKE-KEY-0003"

_WAIT = 0.5
_FINISH = 15.0


def _fingerprinter() -> KeyFingerprinter:
    return KeyFingerprinter(os.urandom(MASTER_KEY_BYTES))


def _snapshot(account_id: str | None) -> PermissionSnapshot:
    return PermissionSnapshot(
        wallet_permissions=frozenset(), read_only=False, account_id=account_id
    )


def _saved(result: SaveResult) -> Saved:
    assert isinstance(result, Saved), f"expected SAVED, got {result.outcome}"
    return result


def _refused(result: SaveResult) -> SaveRefused:
    assert isinstance(result, SaveRefused), "expected a refusal, got SAVED"
    return result


# --------------------------------------------------------------------------
# What the use case hands the vault (fakes)
# --------------------------------------------------------------------------


async def test_the_vault_gets_the_keys_fingerprint_and_the_venues_account_id() -> None:
    fingerprinter = _fingerprinter()
    h = Harness(RecordingInspector(_snapshot(ACCOUNT_ONE)), fingerprinter=fingerprinter)

    _saved(await h.save(bybit_credential(KEY_ONE)))

    (identity,) = h.writer.identities
    assert identity is not None
    assert identity.api_key_fingerprint == fingerprinter.fingerprint(KEY_ONE)
    assert identity.exchange_account_id == ACCOUNT_ONE


async def test_a_key_of_a_venue_that_names_no_account_is_stored_with_its_fingerprint_only() -> None:
    fingerprinter = _fingerprinter()
    h = Harness(RecordingInspector(PermissionSnapshot()), fingerprinter=fingerprinter)

    _saved(await h.save(binance_credential(KEY_ONE), BOTH))

    (identity,) = h.writer.identities
    assert identity is not None
    assert identity.api_key_fingerprint == fingerprinter.fingerprint(KEY_ONE)
    assert identity.exchange_account_id is None


async def test_a_bybit_payload_without_a_user_id_still_saves_with_its_fingerprint_only() -> None:
    """D3: refusing it would refuse every key the day the payload changes."""
    h = Harness(RecordingInspector(_snapshot(None)), fingerprinter=_fingerprinter())

    _saved(await h.save(bybit_credential(KEY_ONE)))

    (identity,) = h.writer.identities
    assert identity is not None
    assert identity.exchange_account_id is None
    assert h.commit.commits == 1


async def test_a_refusal_by_the_store_is_exchange_account_taken_and_nothing_else_happens() -> None:
    h = Harness(
        RecordingInspector(_snapshot(ACCOUNT_ONE)),
        writer=_losing_writer(),
        fingerprinter=_fingerprinter(),
    )

    result = _refused(await h.save(bybit_credential(KEY_ONE)))

    assert result.outcome is SaveOutcome.EXCHANGE_ACCOUNT_TAKEN
    assert "bybit" in result.detail
    assert h.pools.enabled == []
    assert h.commit.commits == 0


def _losing_writer() -> RecordingWriter:
    """A writer whose store always loses to another user's key."""
    return RecordingWriter(error=ExchangeAccountTaken("another user already holds this account"))


async def test_the_logs_of_a_saved_and_of_a_refused_key_carry_no_fingerprint_and_no_account_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fingerprinter = _fingerprinter()
    saved = Harness(RecordingInspector(_snapshot(ACCOUNT_ONE)), fingerprinter=fingerprinter)
    refused = Harness(
        RecordingInspector(_snapshot(ACCOUNT_ONE)),
        writer=_losing_writer(),
        fingerprinter=fingerprinter,
    )

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        _saved(await saved.save(bybit_credential(KEY_ONE)))
        _refused(await refused.save(bybit_credential(KEY_ONE)))

    assert fingerprinter.fingerprint(KEY_ONE) not in caplog.text
    assert ACCOUNT_ONE not in caplog.text
    refusal = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(refusal) == 1
    assert "EXCHANGE_ACCOUNT_TAKEN" in refusal[0].getMessage()


# --------------------------------------------------------------------------
# Real PostgreSQL: the refusal through the real vault
# --------------------------------------------------------------------------


@pytest.fixture
def master_key() -> bytes:
    return os.urandom(MASTER_KEY_BYTES)


@pytest.fixture
def fingerprinter() -> KeyFingerprinter:
    return _fingerprinter()


@pytest.fixture(autouse=True)
async def _clean(pg_session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE exchange_credentials, capital_pools CASCADE"))
        await session.commit()


def _real(
    session: AsyncSession,
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
    snapshot: PermissionSnapshot,
) -> SaveCredential:
    clock = TickingClock(NOW)
    inspector = RecordingInspector(snapshot)
    return SaveCredential(
        registry_for(inspector),
        SqlAlchemyCredentialVault(session, EnvelopeCipher(master_key), clock),
        SqlAlchemyCapitalPoolWriter(session),
        session,
        clock,
        PoolLockAdapter(session),
        SqlAlchemyLiveExposure(session),
        fingerprinter=fingerprinter,
    )


async def _two_users(factory: async_sessionmaker[AsyncSession]) -> UUID:
    """The owner's pools on both exchanges, a second user, and theirs."""
    async with factory() as session:
        other = await seed_other_user(session)
        for user in (OWNER_ID, other):
            for market in (("bybit", "usdt-m", "USDT"), ("binance", "usdt-m", "USDT")):
                await seed_pool(session, market, user_id=user, enabled=False)
        await session.commit()
    return other


async def _save_as(
    factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
    user_id: UUID,
    credential_key: str,
    *,
    exchange: str = "bybit",
    account_id: str | None = None,
) -> SaveResult:
    async with factory() as session:
        if exchange == "binance":
            # Binance's inspector observes nothing: its snapshot is empty.
            use_case = _real(session, master_key, fingerprinter, PermissionSnapshot())
            return await use_case.execute(user_id, binance_credential(credential_key), BOTH)
        use_case = _real(session, master_key, fingerprinter, _snapshot(account_id))
        return await use_case.execute(user_id, bybit_credential(credential_key), NEITHER)


async def _rows(
    factory: async_sessionmaker[AsyncSession], user_id: UUID | None = None
) -> list[ExchangeCredentialRow]:
    async with factory() as session:
        query = select(ExchangeCredentialRow).order_by(
            ExchangeCredentialRow.created_at, ExchangeCredentialRow.api_key_last4
        )
        if user_id is not None:
            query = query.where(ExchangeCredentialRow.user_id == user_id)
        return list((await session.execute(query)).scalars())


@pytest.mark.integration
async def test_another_user_saving_the_same_binance_key_is_refused_and_a_is_untouched(
    pg_session_factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _two_users(pg_session_factory)
    _saved(
        await _save_as(
            pg_session_factory, master_key, fingerprinter, OWNER_ID, KEY_ONE, exchange="binance"
        )
    )
    before = await _rows(pg_session_factory, OWNER_ID)

    result = await _save_as(
        pg_session_factory, master_key, fingerprinter, other, KEY_ONE, exchange="binance"
    )

    assert _refused(result).outcome is SaveOutcome.EXCHANGE_ACCOUNT_TAKEN
    assert await _rows(pg_session_factory, other) == []
    after = await _rows(pg_session_factory, OWNER_ID)
    assert [(r.id, r.is_active, r.updated_at) for r in after] == [
        (r.id, r.is_active, r.updated_at) for r in before
    ]
    assert after[0].api_key_fingerprint == fingerprinter.fingerprint(KEY_ONE)


@pytest.mark.integration
async def test_another_user_saving_a_different_bybit_key_of_the_same_account_is_refused(
    pg_session_factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _two_users(pg_session_factory)
    _saved(
        await _save_as(
            pg_session_factory, master_key, fingerprinter, OWNER_ID, KEY_ONE, account_id=ACCOUNT_ONE
        )
    )

    result = await _save_as(
        pg_session_factory, master_key, fingerprinter, other, KEY_TWO, account_id=ACCOUNT_ONE
    )

    assert _refused(result).outcome is SaveOutcome.EXCHANGE_ACCOUNT_TAKEN
    assert await _rows(pg_session_factory, other) == []


@pytest.mark.integration
async def test_a_user_re_saving_or_rotating_their_own_key_is_never_refused(
    pg_session_factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    await _two_users(pg_session_factory)
    for key in (KEY_ONE, KEY_ONE, KEY_TWO):
        result = await _save_as(
            pg_session_factory, master_key, fingerprinter, OWNER_ID, key, account_id=ACCOUNT_ONE
        )
        _saved(result)

    rows = await _rows(pg_session_factory, OWNER_ID)
    assert [r.is_active for r in rows].count(True) == 1
    assert len(rows) == 3


@pytest.mark.integration
async def test_a_second_save_by_the_same_user_still_supersedes_their_first(
    pg_session_factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    await _two_users(pg_session_factory)
    _saved(await _save_as(pg_session_factory, master_key, fingerprinter, OWNER_ID, KEY_ONE))
    _saved(await _save_as(pg_session_factory, master_key, fingerprinter, OWNER_ID, KEY_TWO))

    rows = await _rows(pg_session_factory, OWNER_ID)

    assert [(r.api_key_last4, r.is_active) for r in rows] == [("0001", False), ("0002", True)]


@pytest.mark.integration
async def test_once_a_key_is_deactivated_another_user_can_save_it(
    pg_session_factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _two_users(pg_session_factory)
    _saved(
        await _save_as(
            pg_session_factory, master_key, fingerprinter, OWNER_ID, KEY_ONE, account_id=ACCOUNT_ONE
        )
    )
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE exchange_credentials SET is_active = false WHERE user_id = :u"),
            {"u": OWNER_ID},
        )
        await session.commit()

    result = await _save_as(
        pg_session_factory, master_key, fingerprinter, other, KEY_ONE, account_id=ACCOUNT_ONE
    )

    _saved(result)


@pytest.mark.integration
async def test_two_users_saving_one_key_at_once_end_with_one_saved_and_one_refused(
    pg_session_factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    """The first user's key is stored and not yet committed. The second user's whole
    save waits on the unique index for it (``not task.done()``), then is refused
    as ``EXCHANGE_ACCOUNT_TAKEN``: not ``CONCURRENT_SAVE``, which is one user
    racing themselves, and never an exception."""
    other = await _two_users(pg_session_factory)
    clock = TickingClock(NOW)
    facts = KeyFacts.unrecorded(trade_capable=True)

    identity = CredentialIdentity(fingerprinter.fingerprint(KEY_ONE))
    async with pg_session_factory() as winner:
        await SqlAlchemyCredentialVault(winner, EnvelopeCipher(master_key), clock).store(
            OWNER_ID, bybit_credential(KEY_ONE), facts, identity
        )
        loser = asyncio.create_task(
            _save_as(pg_session_factory, master_key, fingerprinter, other, KEY_ONE)
        )
        await asyncio.wait({loser}, timeout=_WAIT)
        still_waiting = not loser.done()

        await winner.commit()
        (outcome,) = await asyncio.gather(loser, return_exceptions=True)

    assert still_waiting, "the second save did not wait for the first user's open insert"
    assert not isinstance(outcome, BaseException), type(outcome).__name__
    assert _refused(outcome).outcome is SaveOutcome.EXCHANGE_ACCOUNT_TAKEN
    assert await _rows(pg_session_factory, other) == []
