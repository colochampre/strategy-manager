"""The notices of a payment [DB] (paid-plans PP.5c, S8, ex25).

Every payment credited gives one NOTICE item, ``payment:<ledger entry>``, read from the
ledger at request time and stored nowhere. Which of the three it is depends on what the
payment found when it arrived, which the ledger kept:

* ``PAYMENT_PURCHASED``: it covered the armed purchase and bought the plan (the PURCHASE row
  written in the same instant); ``detail`` ``amount``, ``network``, ``plan``, ``period``,
  ``plan_until`` and the ``balance`` left after the purchase;
* ``PAYMENT_SHORT``: a purchase was armed and the balance still lacks its price; ``detail``
  ``amount``, ``network``, ``balance``, ``plan``, ``period``, ``price`` and ``missing``;
* ``PAYMENT_BALANCE``: nothing was armed, so it stays in the balance; ``detail`` ``amount``,
  ``network`` and ``balance``.

The rows are made by the real use cases, ``ArmPurchase`` and ``CreditPayment``.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.use_cases import (
    ArmPurchase,
    CancelArmedPurchase,
    CreditPayment,
)
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.infrastructure.store import SqlAlchemyBillingStore
from strategy_manager.identity.domain.plan import Plan
from strategy_manager.main import create_app
from strategy_manager.notifications.infrastructure.router import get_clock
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import get_settings
from tests.identity_auth import OTHER_HEADERS, act_as, sign_in_as_admin
from tests.notifications.test_notifications_router import ITEM_KEYS, _get, _unseen
from tests.owner import seed_other_user

pytestmark = pytest.mark.integration

#: The settings' default prices, which the feed prices an armed purchase at.
PRICES = Prices(
    {
        (Plan.PRO, Period.MONTH): Decimal("10"),
        (Plan.PRO, Period.YEAR): Decimal("100"),
        (Plan.PREMIUM, Period.MONTH): Decimal("20"),
        (Plan.PREMIUM, Period.YEAR): Decimal("200"),
    }
)
T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
LATER = T0 + timedelta(hours=1)
NOW = T0 + timedelta(days=1)


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)


@pytest.fixture(autouse=True)
async def _clean_ledger(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[None]:
    """The test database outlives the module: no balance may be left behind in it."""

    async def clean() -> None:
        async with pg_session_factory() as session:
            await session.execute(text("TRUNCATE billing_entries, billing_accounts"))
            await session.commit()

    await clean()
    yield
    await clean()


class _Clock:
    def now(self) -> datetime:
        return NOW


@asynccontextmanager
async def _feed(
    factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    settings_update: dict[str, Any] | None = None,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"dry_run": False, **(settings_update or {})}
    )
    app.dependency_overrides[get_clock] = lambda: _Clock()
    act_as(app, user_id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        yield api


async def _user(factory: async_sessionmaker[AsyncSession]) -> UUID:
    async with factory() as session:
        user_id = await seed_other_user(session)
        await session.commit()
    return user_id


async def _arm(
    factory: async_sessionmaker[AsyncSession],
    user: UUID,
    plan: Plan,
    period: Period,
    now: datetime = T0,
) -> None:
    async with factory() as session:
        await ArmPurchase(SqlAlchemyBillingStore(session), PRICES, session).execute(
            user, plan, period, now
        )


async def _pay(
    factory: async_sessionmaker[AsyncSession],
    user: UUID,
    amount: str,
    tx_id: str,
    *,
    network: str = "TRON",
    now: datetime = T0,
) -> None:
    async with factory() as session:
        await CreditPayment(SqlAlchemyBillingStore(session), PRICES, session).execute(
            user, amount=Decimal(amount), network=network, tx_id=tx_id, now=now
        )


async def _entry_id(factory: async_sessionmaker[AsyncSession], tx_id: str) -> str:
    async with factory() as session:
        return str(
            (
                await session.execute(
                    text("SELECT id FROM billing_entries WHERE tx_id = :t"), {"t": tx_id}
                )
            ).scalar_one()
        )


def _payments(body: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(
        (i for i in body["items"] if i["event"].startswith("PAYMENT_")),
        key=lambda i: i["occurred_at"],
    )


async def test_a_payment_that_bought_the_plan_has_the_contracted_shape(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _arm(pg_session_factory, user, Plan.PRO, Period.YEAR)
    await _pay(pg_session_factory, user, "105", "tx-1", network="TRON")

    async with _feed(pg_session_factory, user) as client:
        [item] = _payments(await _get(client, headers=OTHER_HEADERS))

    assert set(item) == ITEM_KEYS
    assert item["id"] == f"payment:{await _entry_id(pg_session_factory, 'tx-1')}"
    assert (item["kind"], item["event"], item["reason"]) == ("NOTICE", "PAYMENT_PURCHASED", None)
    assert datetime.fromisoformat(item["occurred_at"]) == T0
    assert item["detail"] == {
        "amount": "105",
        "network": "TRON",
        "plan": "PRO",
        "period": "YEAR",
        "plan_until": "2027-12-05T23:59:59+00:00",
        "balance": "5",
    }
    for empty in ("strategy_id", "strategy_name", "exchange", "venue", "pair", "side", "currency"):
        assert item[empty] is None, empty


async def test_a_payment_short_of_the_armed_purchase_says_what_is_missing(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH)
    await _pay(pg_session_factory, user, "9", "tx-1", network="BSC")

    async with _feed(pg_session_factory, user) as client:
        [item] = _payments(await _get(client, headers=OTHER_HEADERS))

    assert (item["kind"], item["event"]) == ("NOTICE", "PAYMENT_SHORT")
    assert item["detail"] == {
        "amount": "9",
        "network": "BSC",
        "balance": "9",
        "plan": "PRO",
        "period": "MONTH",
        "price": "10",
        "missing": "1",
    }


@pytest.mark.parametrize("new_price", [Decimal("5"), Decimal("4"), Decimal("1")])
async def test_a_short_notice_keeps_the_price_it_was_credited_at_when_prices_change_later(
    pg_session_factory: async_sessionmaker[AsyncSession], new_price: Decimal
) -> None:
    user = await _user(pg_session_factory)
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH)
    await _pay(pg_session_factory, user, "4", "tx-1", network="BSC")

    # The price setting changes after the payment: the notice must not.
    async with _feed(
        pg_session_factory, user, {"plan_pro_month_price": new_price}
    ) as client:
        [item] = _payments(await _get(client, headers=OTHER_HEADERS))

    assert item["event"] == "PAYMENT_SHORT"
    assert item["detail"]["price"] == "10"
    assert item["detail"]["missing"] == "6"


async def test_a_payment_with_no_purchase_armed_stays_in_the_balance(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _pay(pg_session_factory, user, "40", "tx-1", network="BSC")

    async with _feed(pg_session_factory, user) as client:
        [item] = _payments(await _get(client, headers=OTHER_HEADERS))

    assert (item["kind"], item["event"]) == ("NOTICE", "PAYMENT_BALANCE")
    assert item["detail"] == {"amount": "40", "network": "BSC", "balance": "40"}


async def test_the_payment_that_completes_a_short_one_buys_while_the_short_one_stays_short(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH)
    await _pay(pg_session_factory, user, "9", "tx-1", now=T0)
    await _pay(pg_session_factory, user, "1", "tx-2", now=LATER)

    async with _feed(pg_session_factory, user) as client:
        first, second = _payments(await _get(client, headers=OTHER_HEADERS))

    assert first["event"] == "PAYMENT_SHORT"
    assert second["event"] == "PAYMENT_PURCHASED"
    assert second["detail"]["balance"] == "0"
    assert first["id"] != second["id"]


async def test_a_notice_does_not_change_when_the_purchase_is_cancelled_or_made_later(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH)
    await _pay(pg_session_factory, user, "9", "tx-1", now=T0)
    await _pay(pg_session_factory, user, "40", "tx-2", now=LATER)  # covers it: bought, 39 left
    async with pg_session_factory() as session:
        await CancelArmedPurchase(SqlAlchemyBillingStore(session), session).execute(user, LATER)
    # The balance covers this one, so it is bought at once, on another day than any payment.
    await _arm(pg_session_factory, user, Plan.PREMIUM, Period.MONTH, now=NOW)

    async with _feed(pg_session_factory, user) as client:
        events = [i["event"] for i in _payments(await _get(client, headers=OTHER_HEADERS))]

    assert events == ["PAYMENT_SHORT", "PAYMENT_PURCHASED"]


async def test_a_payment_made_with_nothing_armed_is_not_turned_into_a_purchase_by_a_later_one(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0)
    # The balance covers it, so it is bought at once, a moment after the payment.
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH, now=LATER)

    async with _feed(pg_session_factory, user) as client:
        [item] = _payments(await _get(client, headers=OTHER_HEADERS))

    assert item["event"] == "PAYMENT_BALANCE"


async def test_a_payment_with_another_entry_before_the_purchase_is_not_what_bought_it(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0)
    await _pay(pg_session_factory, user, "5", "tx-2", now=T0)  # an entry between the two
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH, now=T0)  # bought, same instant

    async with _feed(pg_session_factory, user) as client:
        events = {
            i["detail"]["amount"]: i["event"]
            for i in _payments(await _get(client, headers=OTHER_HEADERS))
        }

    # Only the entry a purchase directly follows can have bought it (in practice a purchase
    # is never stamped with the very instant of a payment it did not follow).
    assert events["25"] == "PAYMENT_BALANCE"


async def test_a_deleted_account_gets_none(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _pay(pg_session_factory, user, "40", "tx-1")
    async with pg_session_factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "display_name = NULL, deleted_at = now() WHERE id = :id"
            ),
            {"id": user},
        )
        await session.commit()

    async with _feed(pg_session_factory, user) as client:
        assert _payments(await _get(client, headers=OTHER_HEADERS)) == []


async def test_the_notices_are_nobody_elses(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payer = await _user(pg_session_factory)
    stranger = await _user(pg_session_factory)
    await _pay(pg_session_factory, payer, "40", "tx-1")

    async with _feed(pg_session_factory, stranger) as client:
        assert _payments(await _get(client, headers=OTHER_HEADERS)) == []


async def test_they_are_listed_under_notice_and_flagged_unseen_from_their_instant(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    await _pay(pg_session_factory, user, "40", "tx-1", now=T0)

    async with _feed(pg_session_factory, user) as client:
        notices = await _get(client, headers=OTHER_HEADERS, kind="NOTICE")
        others = await _get(client, headers=OTHER_HEADERS, kind="OPERATION")
        before = await _unseen(client, T0 - timedelta(seconds=1), headers=OTHER_HEADERS)
        after = await _unseen(client, T0, headers=OTHER_HEADERS)

    assert [i["event"] for i in _payments(notices)] == ["PAYMENT_BALANCE"]
    assert _payments(others) == []
    assert before == ["NOTICE"]
    assert after == []
