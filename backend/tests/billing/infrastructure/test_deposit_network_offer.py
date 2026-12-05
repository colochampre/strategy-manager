"""A network is offered, and read, only when its extended key AND its reader's key are set
(paid-plans PP.5c, D22).

``Settings`` is only ever built here, with ``_env_file=None``, never changed afterwards.
The route test drives the real ``deposit_keys`` dependency through ``get_settings``.
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.infrastructure.me_billing_router import deposit_keys
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import Settings, get_settings
from tests.billing.domain.test_deposit import (
    BSC_ADDRESSES,
    BSC_XPUB,
    TRON_ADDRESSES,
    TRON_XPUB,
)
from tests.identity_auth import (
    ADMIN_EMAIL,
    OTHER_EMAIL,
    OTHER_HEADERS,
    sign_in_as_admin,
    waive_profile_gate,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

Factory = async_sessionmaker[AsyncSession]

DEPOSIT = "/api/me/billing/deposit-address"


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_a_network_is_offered_when_its_extended_key_and_its_reader_key_are_set() -> None:
    keys = deposit_keys(
        _settings(
            deposit_xpub_tron=TRON_XPUB,
            deposit_xpub_bsc=BSC_XPUB,
            trongrid_api_key="tron-reader-key",
            nodereal_api_key="bsc-reader-key",
        )
    )

    assert keys == {Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}


def test_a_network_whose_reader_key_is_missing_is_not_offered_and_the_other_still_is() -> None:
    keys = deposit_keys(
        _settings(
            deposit_xpub_tron=TRON_XPUB,
            deposit_xpub_bsc=BSC_XPUB,
            trongrid_api_key=None,
            nodereal_api_key="bsc-reader-key",
        )
    )

    assert keys == {Network.TRON: None, Network.BSC: BSC_XPUB}


def test_a_reader_key_alone_offers_nothing() -> None:
    keys = deposit_keys(_settings(trongrid_api_key="k", nodereal_api_key="k"))

    assert keys == {Network.TRON: None, Network.BSC: None}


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
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()


def _app(factory: Factory, settings: Settings) -> Any:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[get_settings] = lambda: settings
    return app


async def _post(factory: Factory, settings: Settings, network: str) -> Any:
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, settings)),
        base_url="http://test",
        headers=OTHER_HEADERS,
    ) as api:
        return await api.post(DEPOSIT, json={"network": network})


@pytest.mark.integration
async def test_the_route_refuses_a_network_whose_reader_key_is_missing(factory: Factory) -> None:
    settings = _settings(deposit_xpub_tron=TRON_XPUB, deposit_xpub_bsc=BSC_XPUB)

    refused = await _post(factory, settings, "TRON")

    assert refused.status_code == 409
    assert refused.json() == {"detail": {"error": "NETWORK_NOT_CONFIGURED"}}
    async with factory() as session:
        assert (
            await session.execute(text("SELECT count(*) FROM deposit_addresses"))
        ).scalar_one() == 0


@pytest.mark.integration
async def test_the_route_offers_a_network_with_both_keys(factory: Factory) -> None:
    settings = _settings(
        deposit_xpub_tron=TRON_XPUB,
        deposit_xpub_bsc=BSC_XPUB,
        trongrid_api_key="tron-reader-key",
        nodereal_api_key="bsc-reader-key",
    )

    tron = await _post(factory, settings, "TRON")
    bsc = await _post(factory, settings, "BSC")

    assert tron.json() == {"network": "TRON", "address": TRON_ADDRESSES[0]}
    assert bsc.json() == {"network": "BSC", "address": BSC_ADDRESSES[0]}


@pytest.mark.integration
async def test_an_address_already_given_is_still_answered_when_the_reader_key_is_gone(
    factory: Factory,
) -> None:
    both = _settings(deposit_xpub_tron=TRON_XPUB, trongrid_api_key="tron-reader-key")
    first = await _post(factory, both, "TRON")

    without_the_reader = _settings(deposit_xpub_tron=TRON_XPUB)
    again = await _post(factory, without_the_reader, "TRON")

    assert again.status_code == 200
    assert again.json() == first.json()
