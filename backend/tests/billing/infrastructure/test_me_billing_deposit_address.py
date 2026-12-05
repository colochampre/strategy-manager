"""``POST /api/me/billing/deposit-address`` and the addresses in ``GET /api/me/billing``
(paid-plans PP.5b, S7, D16, D21), on real PostgreSQL.

The extended keys are the ones of BIP39's published mnemonic, injected through the
``deposit_keys`` dependency: ``Settings`` is never touched. A refusal answers 409 with
``{"detail": {"error": CODE}}`` and writes nothing.
"""

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.domain.deposit import Network, deposit_address
from strategy_manager.billing.infrastructure.me_billing_router import deposit_keys
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from tests.billing.domain.test_deposit import (
    BSC_ADDRESSES,
    BSC_XPUB,
    TRON_ADDRESSES,
    TRON_XPUB,
)
from tests.identity_auth import (
    ADMIN_EMAIL,
    ADMIN_HEADERS,
    OTHER_EMAIL,
    OTHER_HEADERS,
    sign_in_as_admin,
    waive_profile_gate,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

BILLING = "/api/me/billing"
DEPOSIT = f"{BILLING}/deposit-address"
KEYS: dict[Network, str | None] = {Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)
    waive_profile_gate(monkeypatch)


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await seed_user(session, ADMIN_EMAIL)
        await seed_user(session, OTHER_EMAIL)
        await session.commit()
    yield pg_session_factory
    # The addresses given here must not outlive the test: later modules find these
    # users by e-mail and the shared test database keeps what is left behind.
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()


def _app(factory: Factory, keys: dict[Network, str | None]) -> Any:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[deposit_keys] = lambda: keys
    return app


@pytest.fixture
async def client(factory: Factory) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, KEYS)),
        base_url="http://test",
        headers=OTHER_HEADERS,
    ) as api:
        yield api


async def _rows(factory: Factory) -> list[tuple[Any, ...]]:
    async with factory() as session:
        result = await session.execute(
            text(
                "SELECT u.email, d.network, d.index, d.address FROM deposit_addresses d "
                "JOIN users u ON u.id = d.user_id ORDER BY d.network, d.index"
            )
        )
        return [tuple(row) for row in result]


async def test_the_first_request_assigns_index_zero_and_answers_the_address(
    client: AsyncClient, factory: Factory
) -> None:
    response = await client.post(DEPOSIT, json={"network": "TRON"})

    assert response.status_code == 200
    assert response.json() == {"network": "TRON", "address": TRON_ADDRESSES[0]}
    assert await _rows(factory) == [(OTHER_EMAIL, "TRON", 0, TRON_ADDRESSES[0])]


async def test_asking_again_answers_the_same_address_and_assigns_nothing(
    client: AsyncClient, factory: Factory
) -> None:
    first = await client.post(DEPOSIT, json={"network": "TRON"})
    again = await client.post(DEPOSIT, json={"network": "TRON"})

    assert again.status_code == 200
    assert again.json() == first.json()
    assert len(await _rows(factory)) == 1


async def test_the_next_user_gets_the_next_index(client: AsyncClient, factory: Factory) -> None:
    await client.post(DEPOSIT, json={"network": "TRON"})
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, KEYS)),
        base_url="http://test",
        headers=ADMIN_HEADERS,
    ) as admin:
        response = await admin.post(DEPOSIT, json={"network": "TRON"})

    assert response.json()["address"] == TRON_ADDRESSES[1]
    assert await _rows(factory) == [
        (OTHER_EMAIL, "TRON", 0, TRON_ADDRESSES[0]),
        (ADMIN_EMAIL, "TRON", 1, TRON_ADDRESSES[1]),
    ]


async def test_each_network_counts_its_own_indexes_and_uses_its_own_key(
    client: AsyncClient, factory: Factory
) -> None:
    tron = await client.post(DEPOSIT, json={"network": "TRON"})
    bsc = await client.post(DEPOSIT, json={"network": "BSC"})

    assert tron.json()["address"] == TRON_ADDRESSES[0]
    assert bsc.json() == {"network": "BSC", "address": BSC_ADDRESSES[0]}
    assert await _rows(factory) == [
        (OTHER_EMAIL, "BSC", 0, BSC_ADDRESSES[0]),
        (OTHER_EMAIL, "TRON", 0, TRON_ADDRESSES[0]),
    ]


async def test_the_next_index_follows_the_highest_one_given(
    client: AsyncClient, factory: Factory
) -> None:
    async with factory() as session:
        admin = (
            await session.execute(text("SELECT id FROM users WHERE email = :e"), {"e": ADMIN_EMAIL})
        ).scalar_one()
        await session.execute(
            text(
                "INSERT INTO deposit_addresses (id, user_id, network, index, address, created_at) "
                "VALUES (gen_random_uuid(), :u, 'TRON', 5, 'Tfive', now())"
            ),
            {"u": admin},
        )
        await session.commit()

    response = await client.post(DEPOSIT, json={"network": "TRON"})

    # Index 6, not 0: an index is never reused.
    assert response.json()["address"] == deposit_address(TRON_XPUB, Network.TRON, 6)


async def test_a_network_with_no_key_is_refused_and_writes_nothing(
    factory: Factory,
) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, {Network.TRON: None, Network.BSC: BSC_XPUB})),
        base_url="http://test",
        headers=OTHER_HEADERS,
    ) as api:
        response = await api.post(DEPOSIT, json={"network": "TRON"})

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "NETWORK_NOT_CONFIGURED"}}
    assert await _rows(factory) == []


async def test_a_key_that_does_not_parse_is_logged_without_the_key_and_refused(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    broken = "xpubNOT-A-KEY-THAT-PARSES"
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, {Network.TRON: broken, Network.BSC: None})),
        base_url="http://test",
        headers=OTHER_HEADERS,
    ) as api:
        with caplog.at_level(logging.ERROR):
            response = await api.post(DEPOSIT, json={"network": "TRON"})

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "NETWORK_NOT_CONFIGURED"}}
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert errors
    assert any("TRON" in record.getMessage() for record in errors)
    assert all(broken not in record.getMessage() for record in errors)
    assert await _rows(factory) == []


async def test_an_address_already_given_is_still_answered_when_the_key_is_gone(
    client: AsyncClient, factory: Factory
) -> None:
    first = await client.post(DEPOSIT, json={"network": "TRON"})
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, {Network.TRON: None, Network.BSC: None})),
        base_url="http://test",
        headers=OTHER_HEADERS,
    ) as api:
        again = await api.post(DEPOSIT, json={"network": "TRON"})

    assert again.status_code == 200
    assert again.json() == first.json()


async def test_an_unknown_network_is_not_a_request(client: AsyncClient, factory: Factory) -> None:
    response = await client.post(DEPOSIT, json={"network": "ETH"})

    assert response.status_code == 422
    assert await _rows(factory) == []


async def test_assigning_an_address_takes_no_billing_account(
    client: AsyncClient, factory: Factory
) -> None:
    await client.post(DEPOSIT, json={"network": "TRON"})

    async with factory() as session:
        accounts = (
            await session.execute(text("SELECT count(*) FROM billing_accounts"))
        ).scalar_one()
    assert accounts == 0


# --- what the screen reads ---------------------------------------------------------------


async def test_the_billing_read_lists_the_addresses_given_and_assigns_none(
    client: AsyncClient, factory: Factory
) -> None:
    before = await client.get(BILLING)
    assert before.json()["deposit_addresses"] == []
    assert await _rows(factory) == []  # reading assigned nothing

    await client.post(DEPOSIT, json={"network": "BSC"})
    await client.post(DEPOSIT, json={"network": "TRON"})
    after = await client.get(BILLING)

    assert after.json()["deposit_addresses"] == [
        {"network": "BSC", "address": BSC_ADDRESSES[0]},
        {"network": "TRON", "address": TRON_ADDRESSES[0]},
    ]


async def test_the_billing_read_lists_only_the_users_own_addresses(
    client: AsyncClient, factory: Factory
) -> None:
    await client.post(DEPOSIT, json={"network": "TRON"})
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, KEYS)),
        base_url="http://test",
        headers=ADMIN_HEADERS,
    ) as admin:
        await admin.post(DEPOSIT, json={"network": "TRON"})
        seen = (await admin.get(BILLING)).json()["deposit_addresses"]

    assert seen == [{"network": "TRON", "address": TRON_ADDRESSES[1]}]
