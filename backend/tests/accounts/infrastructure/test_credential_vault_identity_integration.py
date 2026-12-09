"""One user per exchange account, at the vault (account-uniqueness AU.2, S2).

Real PostgreSQL: the two partial unique indexes on ``exchange_credentials`` are
what refuse a second user, so a fake session would prove nothing. Every key, secret,
fingerprint and account id below is made up.

* The same fingerprint, or the same venue account id, held ACTIVE by another user
  on the same exchange is refused as ``ExchangeAccountTaken``, and the refused
  user's own previous key stays active (the savepoint undoes the supersede).
* The same user re-saving or rotating is never refused: the supersede runs first.
* A deactivated key frees both values; another exchange never collides.
* Two users saving one fingerprint at once: the second waits for the first's
  commit and is then refused, never a server error.
"""

import asyncio
import os
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.accounts.domain.errors import ExchangeAccountTaken
from strategy_manager.accounts.domain.exchange_credential import (
    CredentialIdentity,
    ExchangeCredential,
    KeyFacts,
)
from strategy_manager.accounts.infrastructure.credential_vault import SqlAlchemyCredentialVault
from strategy_manager.accounts.infrastructure.models import ExchangeCredentialRow
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.crypto import MASTER_KEY_BYTES, EnvelopeCipher
from tests.owner import OWNER_ID, seed_other_user

pytestmark = pytest.mark.integration

FACTS = KeyFacts.unrecorded(trade_capable=True)
SECRET = "IDENTITY-FAKE-SECRET-wxyz"

FINGERPRINT_A = "a" * 64
FINGERPRINT_B = "b" * 64
FINGERPRINT_C = "c" * 64
ACCOUNT_ONE = "900000001"
ACCOUNT_TWO = "900000002"

_WAIT = 0.5
_FINISH = 15.0


@pytest.fixture
def master_key() -> bytes:
    return os.urandom(MASTER_KEY_BYTES)


@pytest.fixture(autouse=True)
async def _clean(pg_session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE exchange_credentials CASCADE"))
        await session.commit()


def _credential(exchange: str = "bybit", api_key: str = "IDENTITY-KEY-0001") -> ExchangeCredential:
    return ExchangeCredential(
        exchange=exchange, label="default", api_key=api_key, api_secret=SECRET
    )


def _vault(session: AsyncSession, master_key: bytes) -> SqlAlchemyCredentialVault:
    return SqlAlchemyCredentialVault(session, EnvelopeCipher(master_key), SystemClock())


async def _save(
    factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    user_id: UUID,
    credential: ExchangeCredential,
    identity: CredentialIdentity | None,
) -> None:
    async with factory() as session:
        await _vault(session, master_key).store(user_id, credential, FACTS, identity)
        await session.commit()


async def _other_user(factory: async_sessionmaker[AsyncSession]) -> UUID:
    async with factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    return other


async def _rows(
    factory: async_sessionmaker[AsyncSession], user_id: UUID
) -> list[ExchangeCredentialRow]:
    async with factory() as session:
        result = await session.execute(
            select(ExchangeCredentialRow)
            .where(ExchangeCredentialRow.user_id == user_id)
            .order_by(ExchangeCredentialRow.created_at, ExchangeCredentialRow.id)
        )
        return list(result.scalars())


async def test_the_identity_is_stored_with_the_key(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    await _save(
        pg_session_factory,
        master_key,
        OWNER_ID,
        _credential(),
        CredentialIdentity(FINGERPRINT_A, ACCOUNT_ONE),
    )

    (row,) = await _rows(pg_session_factory, OWNER_ID)

    assert row.api_key_fingerprint == FINGERPRINT_A
    assert row.exchange_account_id == ACCOUNT_ONE


async def test_another_user_cannot_save_a_key_with_the_same_fingerprint(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    other = await _other_user(pg_session_factory)
    await _save(
        pg_session_factory, master_key, OWNER_ID, _credential(), CredentialIdentity(FINGERPRINT_A)
    )
    before = await _rows(pg_session_factory, OWNER_ID)

    with pytest.raises(ExchangeAccountTaken):
        await _save(
            pg_session_factory,
            master_key,
            other,
            _credential(api_key="IDENTITY-KEY-0002"),
            CredentialIdentity(FINGERPRINT_A),
        )

    assert await _rows(pg_session_factory, other) == []
    after = await _rows(pg_session_factory, OWNER_ID)
    assert [(row.id, row.is_active, row.updated_at) for row in after] == [
        (row.id, row.is_active, row.updated_at) for row in before
    ]


async def test_another_user_cannot_save_a_different_key_of_the_same_exchange_account(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    other = await _other_user(pg_session_factory)
    await _save(
        pg_session_factory,
        master_key,
        OWNER_ID,
        _credential(),
        CredentialIdentity(FINGERPRINT_A, ACCOUNT_ONE),
    )

    with pytest.raises(ExchangeAccountTaken):
        await _save(
            pg_session_factory,
            master_key,
            other,
            _credential(api_key="IDENTITY-KEY-0002"),
            CredentialIdentity(FINGERPRINT_B, ACCOUNT_ONE),
        )

    assert await _rows(pg_session_factory, other) == []


async def test_a_refused_save_leaves_the_refused_users_own_key_active(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    other = await _other_user(pg_session_factory)
    await _save(
        pg_session_factory, master_key, OWNER_ID, _credential(), CredentialIdentity(FINGERPRINT_A)
    )
    await _save(
        pg_session_factory,
        master_key,
        other,
        _credential(api_key="IDENTITY-KEY-0002"),
        CredentialIdentity(FINGERPRINT_B),
    )

    with pytest.raises(ExchangeAccountTaken):
        await _save(
            pg_session_factory,
            master_key,
            other,
            _credential(api_key="IDENTITY-KEY-0003"),
            CredentialIdentity(FINGERPRINT_A),
        )

    rows = await _rows(pg_session_factory, other)
    assert [(row.api_key_fingerprint, row.is_active) for row in rows] == [(FINGERPRINT_B, True)]


async def test_the_same_user_saving_their_own_key_again_is_never_refused(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    identity = CredentialIdentity(FINGERPRINT_A, ACCOUNT_ONE)
    await _save(pg_session_factory, master_key, OWNER_ID, _credential(), identity)

    await _save(pg_session_factory, master_key, OWNER_ID, _credential(), identity)

    rows = await _rows(pg_session_factory, OWNER_ID)
    assert sorted(row.is_active for row in rows) == [False, True]


async def test_the_same_user_rotating_to_another_key_of_the_same_account_is_never_refused(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    await _save(
        pg_session_factory,
        master_key,
        OWNER_ID,
        _credential(),
        CredentialIdentity(FINGERPRINT_A, ACCOUNT_ONE),
    )

    await _save(
        pg_session_factory,
        master_key,
        OWNER_ID,
        _credential(api_key="IDENTITY-KEY-0002"),
        CredentialIdentity(FINGERPRINT_B, ACCOUNT_ONE),
    )

    rows = await _rows(pg_session_factory, OWNER_ID)
    assert [row.api_key_fingerprint for row in rows if row.is_active] == [FINGERPRINT_B]


async def test_a_deactivated_key_frees_its_fingerprint_and_its_account(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    other = await _other_user(pg_session_factory)
    await _save(
        pg_session_factory,
        master_key,
        OWNER_ID,
        _credential(),
        CredentialIdentity(FINGERPRINT_A, ACCOUNT_ONE),
    )
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE exchange_credentials SET is_active = false WHERE user_id = :u"),
            {"u": OWNER_ID},
        )
        await session.commit()

    await _save(
        pg_session_factory,
        master_key,
        other,
        _credential(api_key="IDENTITY-KEY-0002"),
        CredentialIdentity(FINGERPRINT_A, ACCOUNT_ONE),
    )

    rows = await _rows(pg_session_factory, other)
    assert [row.is_active for row in rows] == [True]


async def test_the_same_fingerprint_on_another_exchange_is_not_the_same_account(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    other = await _other_user(pg_session_factory)
    await _save(
        pg_session_factory, master_key, OWNER_ID, _credential(), CredentialIdentity(FINGERPRINT_A)
    )

    await _save(
        pg_session_factory,
        master_key,
        other,
        _credential(exchange="binance"),
        CredentialIdentity(FINGERPRINT_A),
    )

    assert len(await _rows(pg_session_factory, other)) == 1


async def test_a_key_saved_without_an_identity_never_collides(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    other = await _other_user(pg_session_factory)
    await _save(pg_session_factory, master_key, OWNER_ID, _credential(), None)

    await _save(pg_session_factory, master_key, other, _credential(), None)

    assert len(await _rows(pg_session_factory, other)) == 1


async def test_two_users_saving_one_key_at_once_end_with_one_saved_and_one_refused(
    pg_session_factory: async_sessionmaker[AsyncSession], master_key: bytes
) -> None:
    """The first save is flushed and NOT committed; the second must wait on the
    unique index for it (a lock wait in ``pg_locks``), and is refused once the
    first commits. The refusal is the same typed error as a sequential one."""
    other = await _other_user(pg_session_factory)
    identity = CredentialIdentity(FINGERPRINT_C)

    async with pg_session_factory() as first, pg_session_factory() as probe:
        await _vault(first, master_key).store(OWNER_ID, _credential(), FACTS, identity)

        second = asyncio.create_task(
            _save(
                pg_session_factory,
                master_key,
                other,
                _credential(api_key="IDENTITY-KEY-0002"),
                identity,
            )
        )
        await asyncio.wait({second}, timeout=_WAIT)
        assert not second.done(), "the second save did not wait for the first"
        waiting = (
            await probe.execute(text("SELECT count(*) FROM pg_locks WHERE NOT granted"))
        ).scalar_one()
        assert waiting >= 1

        await first.commit()
        await asyncio.wait({second}, timeout=_FINISH)

    assert second.done()
    assert isinstance(second.exception(), ExchangeAccountTaken)
    assert await _rows(pg_session_factory, other) == []
    assert len(await _rows(pg_session_factory, OWNER_ID)) == 1
