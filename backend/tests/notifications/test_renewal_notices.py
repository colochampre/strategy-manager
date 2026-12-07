"""The notices of an automatic renewal [DB] (paid-plans PP.5d, D24, ex25).

Every renewal the job made, done or not, gives one NOTICE item, ``renewal:<ledger entry>``,
read from the rows the job wrote and stored nowhere:

* ``PLAN_RENEWED``, from an automatic ``PURCHASE``: ``detail`` ``plan``, ``period``, the
  ``price`` drawn, the new ``plan_until`` and the ``balance`` left;
* ``PLAN_NOT_RENEWED``, from a ``RENEWAL_NOT_DONE``: ``plan``, ``period``, the ``price`` it
  would have drawn, the ``balance`` that did not cover it, and ``grace_until``.

The rows are made by the real use cases. A purchase the user made is not a renewal.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.use_cases import RenewPlan, SetRenewal
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.infrastructure.store import SqlAlchemyBillingStore
from strategy_manager.identity.domain.plan import Plan
from tests.identity_auth import OTHER_HEADERS
from tests.notifications.test_notifications_router import ITEM_KEYS, _get, _unseen
from tests.notifications.test_payment_notices import (
    PRICES,
    T0,
    _arm,
    _clean_ledger,  # noqa: F401
    _entry_id,
    _feed,
    _pay,
    _payments,
    _signed_in,  # noqa: F401
    _user,
)

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

#: The plan's date: T0 (Dec 5) is four days into its grace, and the feed is read a day later.
DATE = datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def _plans_reset(pg_session_factory: Factory) -> AsyncIterator[None]:
    """The test database outlives the module: no user may stay on a plan in it."""
    yield
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE users SET plan = 'FREE', plan_until = NULL WHERE plan <> 'FREE'")
        )
        await session.commit()


async def _on_a_plan(
    factory: Factory,
    user: UUID,
    plan: Plan = Plan.PRO,
    *,
    period: Period = Period.MONTH,
    renewal_plan: Plan | None = None,
) -> None:
    """A paid plan whose date has passed, with the renewal on."""
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id"),
            {"plan": plan.value, "until": DATE, "id": user},
        )
        await session.commit()
    async with factory() as session:
        await SetRenewal(SqlAlchemyBillingStore(session), session).execute(
            user, auto_renew=True, period=period, renewal_plan=renewal_plan, now=T0
        )


async def _renew(factory: Factory, user: UUID, now: datetime = T0) -> None:
    async with factory() as session:
        await RenewPlan(SqlAlchemyBillingStore(session), PRICES, session).execute(user, now)


async def _ledger_id(factory: Factory, user: UUID, kind: str) -> str:
    async with factory() as session:
        return str(
            (
                await session.execute(
                    text("SELECT id FROM billing_entries WHERE user_id = :u AND kind = :k"),
                    {"u": user, "k": kind},
                )
            ).scalar_one()
        )


def _renewals(body: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(
        (i for i in body["items"] if i["event"] in ("PLAN_RENEWED", "PLAN_NOT_RENEWED")),
        key=lambda i: i["occurred_at"],
    )


async def test_a_renewal_made_has_the_contracted_shape(pg_session_factory: Factory) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user)
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0 - timedelta(hours=1))
    await _renew(pg_session_factory, user)

    async with _feed(pg_session_factory, user) as client:
        items = _renewals(await _get(client, headers=OTHER_HEADERS))

    assert len(items) == 1
    [item] = items
    assert set(item) == ITEM_KEYS
    assert item["id"] == f"renewal:{await _ledger_id(pg_session_factory, user, 'PURCHASE')}"
    assert (item["kind"], item["event"], item["reason"]) == ("NOTICE", "PLAN_RENEWED", None)
    assert datetime.fromisoformat(item["occurred_at"]) == T0
    assert item["detail"] == {
        "plan": "PRO",
        "period": "MONTH",
        "price": "10",
        "plan_until": "2027-01-01T23:59:59+00:00",
        "balance": "15",
    }
    for empty in ("strategy_id", "strategy_name", "exchange", "venue", "pair", "side", "currency"):
        assert item[empty] is None, empty


async def test_a_renewal_not_done_has_the_contracted_shape(pg_session_factory: Factory) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user, Plan.PRO, period=Period.YEAR)
    await _pay(pg_session_factory, user, "40", "tx-1", now=T0 - timedelta(hours=1))
    await _renew(pg_session_factory, user)

    async with _feed(pg_session_factory, user) as client:
        items = _renewals(await _get(client, headers=OTHER_HEADERS))

    assert len(items) == 1
    [item] = items
    assert set(item) == ITEM_KEYS
    row = await _ledger_id(pg_session_factory, user, "RENEWAL_NOT_DONE")
    assert item["id"] == f"renewal:{row}"
    assert (item["kind"], item["event"]) == ("NOTICE", "PLAN_NOT_RENEWED")
    assert datetime.fromisoformat(item["occurred_at"]) == T0
    assert item["detail"] == {
        "plan": "PRO",
        "period": "YEAR",
        "price": "100",
        "balance": "40",
        "grace_until": "2026-12-08T23:59:59+00:00",
    }


async def test_a_move_down_is_told_as_the_plan_it_bought(pg_session_factory: Factory) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user, Plan.PREMIUM, renewal_plan=Plan.PRO)
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0 - timedelta(hours=1))
    await _renew(pg_session_factory, user)

    async with _feed(pg_session_factory, user) as client:
        [item] = _renewals(await _get(client, headers=OTHER_HEADERS))

    assert item["event"] == "PLAN_RENEWED"
    assert (item["detail"]["plan"], item["detail"]["price"]) == ("PRO", "10")


async def test_a_notice_does_not_change_with_a_later_payment_or_price(
    pg_session_factory: Factory,
) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user)
    await _pay(pg_session_factory, user, "4", "tx-1", now=T0 - timedelta(hours=1))
    await _renew(pg_session_factory, user)  # not done: 4 of 10
    await _pay(pg_session_factory, user, "100", "tx-2", now=T0 + timedelta(hours=1))

    async with _feed(pg_session_factory, user, {"plan_pro_month_price": Decimal("1")}) as client:
        [item] = _renewals(await _get(client, headers=OTHER_HEADERS))

    assert item["event"] == "PLAN_NOT_RENEWED"
    assert (item["detail"]["price"], item["detail"]["balance"]) == ("10", "4")


async def test_a_purchase_the_user_made_is_not_a_renewal(pg_session_factory: Factory) -> None:
    user = await _user(pg_session_factory)
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0 - timedelta(hours=1))
    await _arm(pg_session_factory, user, Plan.PRO, Period.MONTH, now=T0)

    async with _feed(pg_session_factory, user) as client:
        assert _renewals(await _get(client, headers=OTHER_HEADERS)) == []


async def test_an_automatic_purchase_is_never_taken_for_what_a_payment_bought(
    pg_session_factory: Factory,
) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user)
    # The payment stays in the balance, nothing armed. The renewal then buys at the very
    # same instant, so its purchase is the next row after the payment's: the payment's
    # notice must not read it as what the payment bought.
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0)
    await _renew(pg_session_factory, user, now=T0)

    async with _feed(pg_session_factory, user) as client:
        body = await _get(client, headers=OTHER_HEADERS)

    [payment] = _payments(body)
    assert payment["event"] == "PAYMENT_BALANCE"
    assert payment["id"] == f"payment:{await _entry_id(pg_session_factory, 'tx-1')}"
    assert [i["event"] for i in _renewals(body)] == ["PLAN_RENEWED"]


async def test_a_deleted_account_gets_none(pg_session_factory: Factory) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user)
    await _pay(pg_session_factory, user, "25", "tx-1", now=T0 - timedelta(hours=1))
    await _renew(pg_session_factory, user)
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
        assert _renewals(await _get(client, headers=OTHER_HEADERS)) == []


async def test_the_notices_are_nobody_elses(pg_session_factory: Factory) -> None:
    owner = await _user(pg_session_factory)
    stranger = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, owner)
    await _pay(pg_session_factory, owner, "25", "tx-1", now=T0 - timedelta(hours=1))
    await _renew(pg_session_factory, owner)

    async with _feed(pg_session_factory, stranger) as client:
        assert _renewals(await _get(client, headers=OTHER_HEADERS)) == []


async def test_they_are_listed_under_notice_and_flagged_unseen_from_their_instant(
    pg_session_factory: Factory,
) -> None:
    user = await _user(pg_session_factory)
    await _on_a_plan(pg_session_factory, user)
    await _renew(pg_session_factory, user, now=T0)  # no balance: not done

    async with _feed(pg_session_factory, user) as client:
        notices = await _get(client, headers=OTHER_HEADERS, kind="NOTICE")
        others = await _get(client, headers=OTHER_HEADERS, kind="OPERATION")
        before = await _unseen(client, T0 - timedelta(seconds=1), headers=OTHER_HEADERS)
        after = await _unseen(client, T0, headers=OTHER_HEADERS)

    assert [i["event"] for i in _renewals(notices)] == ["PLAN_NOT_RENEWED"]
    assert _renewals(others) == []
    assert "NOTICE" in before
    # The grace notices of the same plan are older than T0, so only the renewal is new.
    assert "NOTICE" not in after
