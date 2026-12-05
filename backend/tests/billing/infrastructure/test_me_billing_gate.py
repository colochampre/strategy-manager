"""The sign-up gate on the billing routes (paid-plans PP.5a; public-site LS4).

Buying, moving up and arranging the renewal wait until the user signed up and accepted the
versions in force. Reading the balance and cancelling an armed purchase are ways out and do
not. The gate is not waived here, unlike in ``test_me_billing_router``.
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from tests.identity_auth import ADMIN_EMAIL, OTHER_EMAIL, OTHER_HEADERS, sign_in_as_admin
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

BILLING = "/api/me/billing"


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await seed_user(session, ADMIN_EMAIL)
        await seed_user(session, OTHER_EMAIL)  # signed in, but never signed up
        await session.commit()
    yield pg_session_factory
    # Nothing bought here may outlive the test: later modules find these users by e-mail.
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()


@pytest.fixture
async def client(factory: Factory) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=OTHER_HEADERS
    ) as api:
        yield api


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", f"{BILLING}/purchase", {"plan": "PRO", "period": "MONTH"}),
        ("POST", f"{BILLING}/move-up", {"plan": "PREMIUM"}),
        ("POST", f"{BILLING}/deposit-address", {"network": "TRON"}),
        (
            "PUT",
            f"{BILLING}/renewal",
            {"auto_renew": True, "period": "MONTH", "renewal_plan": None},
        ),
    ],
)
async def test_a_user_who_has_not_signed_up_cannot_spend_or_arrange_the_balance(
    client: AsyncClient, factory: Factory, method: str, path: str, body: dict[str, Any]
) -> None:
    response = await client.request(method, path, json=body)

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "PROFILE_INCOMPLETE"
    async with factory() as session:
        accounts = (
            await session.execute(text("SELECT count(*) FROM billing_accounts"))
        ).scalar_one()
    assert accounts == 0  # the gate answered before anything was locked or written
    async with factory() as session:
        addresses = (
            await session.execute(text("SELECT count(*) FROM deposit_addresses"))
        ).scalar_one()
    assert addresses == 0


async def test_reading_and_cancelling_are_open_to_a_user_who_has_not_signed_up(
    client: AsyncClient,
) -> None:
    assert (await client.get(BILLING)).status_code == 200
    assert (await client.delete(f"{BILLING}/purchase")).status_code == 204
