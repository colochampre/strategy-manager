"""``/api/me/billing`` (paid-plans PP.5a, S8, D13-D16, D20), on real PostgreSQL.

Every route is the signed-in user's own. A refusal answers 409 with
``{"detail": {"error": CODE}}`` and writes nothing. Amounts travel as strings.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.use_cases import CreditPayment
from strategy_manager.billing.infrastructure.prices import plan_prices
from strategy_manager.billing.infrastructure.store import SqlAlchemyBillingStore
from strategy_manager.identity.infrastructure.dependencies import UNAUTHORIZED_DETAIL
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import Settings
from tests.identity_auth import (
    ADMIN_EMAIL,
    ADMIN_HEADERS,
    FORGED_HEADERS,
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
PURCHASE = f"{BILLING}/purchase"
MOVE_UP = f"{BILLING}/move-up"
RENEWAL = f"{BILLING}/renewal"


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
    # The plans and balances bought here must not outlive the test: later modules
    # find these users by e-mail and would read them as theirs.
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


async def _user_id(factory: Factory, email: str) -> Any:
    async with factory() as session:
        return (
            await session.execute(text("SELECT id FROM users WHERE email = :e"), {"e": email})
        ).scalar_one()


async def _plan(factory: Factory, email: str, plan: str, until: datetime | None) -> None:
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan = :plan, plan_until = :until WHERE email = :e"),
            {"plan": plan, "until": until, "e": email},
        )
        await session.commit()


async def _credit(factory: Factory, email: str, amount: str, tx_id: str) -> None:
    user = await _user_id(factory, email)
    async with factory() as session:
        await CreditPayment(
            SqlAlchemyBillingStore(session), plan_prices(Settings()), session
        ).execute(
            user,
            amount=Decimal(amount),
            network="TRON",
            tx_id=tx_id,
            now=datetime.now(UTC),
        )


def _end_of_day_in(days: int) -> datetime:
    day = (datetime.now(UTC) + timedelta(days=days)).date()
    return datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=UTC)


# --- who may call ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", BILLING, None),
        ("POST", PURCHASE, {"plan": "PRO", "period": "MONTH"}),
        ("DELETE", PURCHASE, None),
        ("POST", MOVE_UP, {"plan": "PREMIUM"}),
        ("PUT", RENEWAL, {"auto_renew": False, "period": "MONTH", "renewal_plan": None}),
    ],
)
async def test_a_request_without_a_signed_in_user_is_refused(
    client: AsyncClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    client.headers.pop(next(iter(OTHER_HEADERS)))  # the fixture signs in; this must not
    for headers in ({}, FORGED_HEADERS):
        response = await client.request(method, path, headers=headers, json=body)

        assert response.status_code == 401
        assert response.json() == {"detail": UNAUTHORIZED_DETAIL}


# --- the read model ----------------------------------------------------------------------


async def test_a_new_user_reads_an_empty_balance_the_prices_and_nothing_pending(
    client: AsyncClient,
) -> None:
    response = await client.get(BILLING)

    assert response.status_code == 200
    assert response.json() == {
        "balance": "0",
        "prices": {
            "PRO": {"MONTH": "10", "YEAR": "100"},
            "PREMIUM": {"MONTH": "20", "YEAR": "200"},
        },
        "limits": {
            "FREE": {"strategies": 2, "subscriptions": 2},
            "PRO": {"strategies": 10, "subscriptions": 10},
            "PREMIUM": {"strategies": 25, "subscriptions": 25},
        },
        "auto_renew": False,
        "renewal_period": "MONTH",
        "renewal_plan": None,
        "armed": None,
        "last_purchase_period": None,
        "move_up": None,
        "entries": [],
        "deposit_addresses": [],
    }
    assert response.headers["cache-control"] == "no-store"


async def test_the_balance_and_the_ledger_read_newest_first_with_amounts_as_strings(
    client: AsyncClient, factory: Factory
) -> None:
    await _credit(factory, OTHER_EMAIL, "4.5", "tx-1")
    await _credit(factory, OTHER_EMAIL, "10", "tx-2")

    body = (await client.get(BILLING)).json()

    assert Decimal(body["balance"]) == Decimal("14.5")
    assert isinstance(body["balance"], str)
    assert [
        (e["kind"], Decimal(e["amount"]), Decimal(e["balance_after"])) for e in body["entries"]
    ] == [
        ("PAYMENT", Decimal("10"), Decimal("14.5")),
        ("PAYMENT", Decimal("4.5"), Decimal("4.5")),
    ]
    newest = body["entries"][0]
    assert isinstance(newest["amount"], str)
    assert (newest["network"], newest["plan"], newest["period"], newest["plan_until_after"]) == (
        "TRON",
        None,
        None,
        None,
    )
    assert set(newest) == {
        "kind",
        "amount",
        "balance_after",
        "plan",
        "period",
        "plan_until_after",
        "network",
        "tx_id",
        "created_at",
    }
    assert [entry["tx_id"] for entry in body["entries"]] == ["tx-2", "tx-1"]


async def test_only_a_payment_carries_a_transaction(client: AsyncClient, factory: Factory) -> None:
    await _credit(factory, OTHER_EMAIL, "25", "tx-1")
    await client.post(PURCHASE, json={"plan": "PRO", "period": "MONTH"})

    entries = (await client.get(BILLING)).json()["entries"]

    assert [(entry["kind"], entry["network"], entry["tx_id"]) for entry in entries] == [
        ("PURCHASE", None, None),
        ("PAYMENT", "TRON", "tx-1"),
    ]


async def test_the_ledger_is_cut_at_fifty_rows(client: AsyncClient, factory: Factory) -> None:
    for index in range(52):
        await _credit(factory, OTHER_EMAIL, "1", f"tx-{index}")

    body = (await client.get(BILLING)).json()

    assert len(body["entries"]) == 50
    assert Decimal(body["balance"]) == Decimal("52")
    assert Decimal(body["entries"][0]["balance_after"]) == Decimal("52")


async def test_each_user_reads_only_their_own_balance(
    client: AsyncClient, factory: Factory
) -> None:
    await _credit(factory, ADMIN_EMAIL, "99", "tx-admin")

    mine = (await client.get(BILLING)).json()
    admins = (await client.get(BILLING, headers=ADMIN_HEADERS)).json()

    assert Decimal(mine["balance"]) == 0 and mine["entries"] == []
    assert Decimal(admins["balance"]) == 99


async def test_a_running_plan_below_premium_previews_the_move_up(
    client: AsyncClient, factory: Factory
) -> None:
    until = _end_of_day_in(10)
    await _plan(factory, OTHER_EMAIL, "PRO", until)

    body = (await client.get(BILLING)).json()

    preview = body["move_up"]
    assert preview["plan"] == "PREMIUM"
    converted = datetime.fromisoformat(preview["until"])
    assert converted.hour == 23 and converted.minute == 59 and converted.second == 59
    assert datetime.now(UTC) + timedelta(days=4) < converted < datetime.now(UTC) + timedelta(days=6)


@pytest.mark.parametrize(
    ("plan", "until"),
    [
        ("FREE", None),
        ("PRO", _end_of_day_in(-1)),  # in grace: no time left to convert
        ("PREMIUM", _end_of_day_in(10)),  # nothing above Premium
    ],
)
async def test_there_is_no_move_up_preview_without_a_running_plan_below_premium(
    client: AsyncClient, factory: Factory, plan: str, until: datetime | None
) -> None:
    await _plan(factory, OTHER_EMAIL, plan, until)

    assert (await client.get(BILLING)).json()["move_up"] is None


# --- buying and arming -------------------------------------------------------------------


async def test_paying_a_plan_the_balance_does_not_cover_arms_it_with_what_is_missing(
    client: AsyncClient, factory: Factory
) -> None:
    await _credit(factory, OTHER_EMAIL, "4", "tx-1")

    response = await client.post(PURCHASE, json={"plan": "PRO", "period": "MONTH"})

    assert response.status_code == 200
    result = response.json()
    assert result["bought"] is False
    assert isinstance(result["missing"], str) and Decimal(result["missing"]) == 6
    armed = (await client.get(BILLING)).json()["armed"]
    assert (armed["plan"], armed["period"], Decimal(armed["price"]), Decimal(armed["missing"])) == (
        "PRO",
        "MONTH",
        10,
        6,
    )


async def test_paying_a_plan_the_balance_covers_buys_it_at_once(
    client: AsyncClient, factory: Factory
) -> None:
    await _credit(factory, OTHER_EMAIL, "25", "tx-1")

    response = await client.post(PURCHASE, json={"plan": "PRO", "period": "MONTH"})

    assert response.json() == {"bought": True, "missing": "0"}
    body = (await client.get(BILLING)).json()
    assert Decimal(body["balance"]) == 15
    assert body["armed"] is None
    assert body["last_purchase_period"] == "MONTH"
    purchase = body["entries"][0]
    assert (purchase["kind"], Decimal(purchase["amount"]), purchase["plan"]) == (
        "PURCHASE",
        Decimal("-10"),
        "PRO",
    )
    plan = (await client.get("/api/me/plan")).json()
    assert plan["plan"] == "PRO"
    assert plan["plan_until"] == purchase["plan_until_after"]


async def test_cancelling_the_armed_purchase_clears_it(client: AsyncClient) -> None:
    await client.post(PURCHASE, json={"plan": "PRO", "period": "MONTH"})

    response = await client.delete(PURCHASE)

    assert response.status_code == 204
    assert (await client.get(BILLING)).json()["armed"] is None
    assert (await client.delete(PURCHASE)).status_code == 204  # nothing armed: still fine


async def test_a_lower_plan_while_a_higher_one_runs_answers_409_and_arms_nothing(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PREMIUM", _end_of_day_in(10))

    response = await client.post(PURCHASE, json={"plan": "PRO", "period": "MONTH"})

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "DOWNGRADE_APPLIES_AT_PERIOD_END"}}
    assert (await client.get(BILLING)).json()["armed"] is None


async def test_buying_free_answers_409(client: AsyncClient) -> None:
    response = await client.post(PURCHASE, json={"plan": "FREE", "period": "MONTH"})

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "PLAN_IS_FREE"}}


async def test_a_plan_or_period_that_does_not_exist_is_a_validation_error(
    client: AsyncClient,
) -> None:
    assert (
        await client.post(PURCHASE, json={"plan": "GOLD", "period": "MONTH"})
    ).status_code == 422
    assert (await client.post(PURCHASE, json={"plan": "PRO", "period": "WEEK"})).status_code == 422


# --- moving up ---------------------------------------------------------------------------


async def test_moving_up_applies_at_once_and_moves_the_date(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _end_of_day_in(10))
    await _credit(factory, OTHER_EMAIL, "3", "tx-1")

    response = await client.post(MOVE_UP, json={"plan": "PREMIUM"})

    assert response.status_code == 200
    body = response.json()
    assert body["plan"] == "PREMIUM"
    plan = (await client.get("/api/me/plan")).json()
    assert (plan["plan"], plan["plan_until"]) == ("PREMIUM", body["plan_until"])
    billing = (await client.get(BILLING)).json()
    assert Decimal(billing["balance"]) == 3  # nothing charged
    assert billing["entries"][0]["kind"] == "MOVE_UP"
    assert Decimal(billing["entries"][0]["amount"]) == 0


async def test_moving_up_on_free_answers_409(client: AsyncClient) -> None:
    response = await client.post(MOVE_UP, json={"plan": "PREMIUM"})

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "PLAN_NOT_RUNNING"}}


async def test_moving_to_a_plan_that_is_not_higher_answers_409(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PREMIUM", _end_of_day_in(10))

    response = await client.post(MOVE_UP, json={"plan": "PRO"})

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "NOT_A_MOVE_UP"}}


# --- the renewal -------------------------------------------------------------------------


async def test_the_renewal_settings_are_saved_and_read_back(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PREMIUM", _end_of_day_in(10))

    response = await client.put(
        RENEWAL, json={"auto_renew": True, "period": "YEAR", "renewal_plan": "PRO"}
    )

    assert response.status_code == 204
    body = (await client.get(BILLING)).json()
    assert (body["auto_renew"], body["renewal_period"], body["renewal_plan"]) == (
        True,
        "YEAR",
        "PRO",
    )


async def test_a_renewal_plan_that_is_not_lower_answers_409_and_saves_nothing(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _end_of_day_in(10))

    response = await client.put(
        RENEWAL, json={"auto_renew": True, "period": "MONTH", "renewal_plan": "PREMIUM"}
    )

    assert response.status_code == 409
    assert response.json() == {"detail": {"error": "MOVE_UP_APPLIES_AT_ONCE"}}
    assert (await client.get(BILLING)).json()["auto_renew"] is False
