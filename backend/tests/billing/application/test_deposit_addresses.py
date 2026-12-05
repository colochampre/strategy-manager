"""Assigning a deposit address, on real PostgreSQL (paid-plans PP.5b, S7, D16, D21).

The next index of a network is read and written under that network's advisory lock, so two
users never get the same one. That is proven with a lock held open by a third transaction
and a poll of the waiting backends, never with ``sleep`` as a barrier.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.deposit_addresses import AssignDepositAddress
from strategy_manager.billing.domain.deposit import AssignedAddress, Network
from strategy_manager.billing.domain.purchase import BillingRefusal, BillingRefusedError
from strategy_manager.billing.infrastructure.deposit_store import SqlAlchemyDepositAddressStore
from tests.billing.domain.test_deposit import (
    BSC_ADDRESSES,
    BSC_XPUB,
    TRON_ADDRESSES,
    TRON_XPUB,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
KEYS: dict[Network, str | None] = {Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}
WAIT_SECONDS = 5.0


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()
    yield pg_session_factory
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()


async def _user(factory: Factory) -> UUID:
    async with factory() as session:
        user_id = await seed_user(session, f"user-{uuid4()}@example.com")
        await session.commit()
    return user_id


async def _assign(
    factory: Factory,
    user: UUID,
    network: Network,
    keys: dict[Network, str | None] | None = None,
) -> AssignedAddress:
    async with factory() as session:
        return await AssignDepositAddress(
            SqlAlchemyDepositAddressStore(session), KEYS if keys is None else keys, session
        ).execute(user, network, NOW)


async def _rows(factory: Factory) -> list[tuple[Any, ...]]:
    async with factory() as session:
        result = await session.execute(
            text(
                'SELECT network, "index", address FROM deposit_addresses ORDER BY network, "index"'
            )
        )
        return [tuple(row) for row in result]


async def test_the_first_address_of_a_network_is_index_zero(factory: Factory) -> None:
    given = await _assign(factory, await _user(factory), Network.TRON)

    assert given == AssignedAddress(Network.TRON, TRON_ADDRESSES[0], 0)
    assert await _rows(factory) == [("TRON", 0, TRON_ADDRESSES[0])]


async def test_a_user_keeps_their_address_and_the_next_user_gets_the_next_index(
    factory: Factory,
) -> None:
    first, second = await _user(factory), await _user(factory)

    a = await _assign(factory, first, Network.BSC)
    b = await _assign(factory, second, Network.BSC)
    again = await _assign(factory, first, Network.BSC)

    assert (a.address, b.address) == (BSC_ADDRESSES[0], BSC_ADDRESSES[1])
    assert again == a
    assert len(await _rows(factory)) == 2


@pytest.mark.parametrize("unset", [None, ""])
async def test_a_network_with_no_key_is_refused_and_writes_nothing(
    factory: Factory, unset: str | None
) -> None:
    user = await _user(factory)

    with pytest.raises(BillingRefusedError) as refused:
        await _assign(factory, user, Network.TRON, {Network.TRON: unset, Network.BSC: BSC_XPUB})

    assert refused.value.refusal is BillingRefusal.NETWORK_NOT_CONFIGURED
    assert await _rows(factory) == []


async def test_an_unknown_user_is_refused(factory: Factory) -> None:
    with pytest.raises(BillingRefusedError) as refused:
        await _assign(factory, uuid4(), Network.TRON)

    assert refused.value.refusal is BillingRefusal.USER_NOT_FOUND
    assert await _rows(factory) == []


async def test_a_deleted_user_is_refused_and_gets_no_address(factory: Factory) -> None:
    user = await _user(factory)
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "display_name = NULL, deleted_at = now() WHERE id = :id"
            ),
            {"id": user},
        )
        await session.commit()

    with pytest.raises(BillingRefusedError) as refused:
        await _assign(factory, user, Network.TRON)

    assert refused.value.refusal is BillingRefusal.USER_NOT_FOUND
    assert await _rows(factory) == []


# --- concurrency -------------------------------------------------------------------------


async def _waiting_on_an_advisory_lock(factory: Factory, wanted: int) -> None:
    """Polls ``pg_stat_activity`` until ``wanted`` backends are blocked on an advisory lock."""
    deadline = asyncio.get_running_loop().time() + WAIT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        async with factory() as session:
            waiting = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                        "AND wait_event_type = 'Lock' AND wait_event = 'advisory'"
                    )
                )
            ).scalar_one()
        if waiting >= wanted:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"fewer than {wanted} operations are waiting on the advisory lock")


@asynccontextmanager
async def _holding(factory: Factory, network: Network) -> AsyncIterator[None]:
    """Another transaction holding the network's lock, released however the block ends."""
    holder = factory()
    try:
        await SqlAlchemyDepositAddressStore(holder).lock_network(network)
        yield
    finally:
        await holder.rollback()
        await holder.close()


async def test_two_users_asking_at_once_wait_on_the_network_lock_and_get_two_indexes(
    factory: Factory,
) -> None:
    first, second = await _user(factory), await _user(factory)

    async with _holding(factory, Network.TRON):  # a transaction mid-assignment
        one = asyncio.create_task(_assign(factory, first, Network.TRON))
        two = asyncio.create_task(_assign(factory, second, Network.TRON))
        await _waiting_on_an_advisory_lock(factory, 2)
        assert not one.done() and not two.done()
        assert await _rows(factory) == []

    given = await asyncio.wait_for(asyncio.gather(one, two), WAIT_SECONDS)

    assert sorted(address.index for address in given) == [0, 1]
    assert len({address.address for address in given}) == 2
    assert [row[1] for row in await _rows(factory)] == [0, 1]


async def test_the_lock_is_per_network(factory: Factory) -> None:
    user = await _user(factory)

    async with _holding(factory, Network.TRON):
        given = await asyncio.wait_for(_assign(factory, user, Network.BSC), WAIT_SECONDS)

    assert given.address == BSC_ADDRESSES[0]


async def test_one_user_asking_twice_at_once_gets_one_address_and_one_row(
    factory: Factory,
) -> None:
    user = await _user(factory)

    async with _holding(factory, Network.TRON):
        one = asyncio.create_task(_assign(factory, user, Network.TRON))
        two = asyncio.create_task(_assign(factory, user, Network.TRON))
        await _waiting_on_an_advisory_lock(factory, 2)
    given = await asyncio.wait_for(asyncio.gather(one, two), WAIT_SECONDS)

    assert given[0] == given[1]
    assert await _rows(factory) == [("TRON", 0, TRON_ADDRESSES[0])]
