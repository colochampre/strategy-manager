"""The renewal of one user, and the run over every user it is due for (paid-plans PP.5d, D24).

On real PostgreSQL. A renewal re-reads everything under the user's ``billing_accounts`` lock
and does nothing unless every condition still holds; it buys, or records why it did not.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.renew_plans import RenewalReport, RenewPlans
from strategy_manager.billing.application.use_cases import RenewPlan, SetRenewal
from strategy_manager.billing.domain.account import RenewalOutcome
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.infrastructure.renewals import SqlAlchemyPlanRenewals
from strategy_manager.billing.infrastructure.store import (
    SqlAlchemyBillingStore,
    SqlAlchemyRenewalCandidates,
)
from strategy_manager.identity.domain.plan import Plan
from tests.billing.application.test_billing_use_cases import (
    NOW,
    PRICES,
    WAIT_SECONDS,
    _account,
    _arm,
    _at,
    _credit,
    _delete,
    _entries,
    _user,
    _wait_for_a_backend_waiting_on_the_account_lock,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    """The shared test database, emptied of users before and after: nothing bought here may
    outlive the test, or leave a user on a plan."""
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()
    yield pg_session_factory
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()

#: Dec 1 is the plan's date in most scenarios: NOW (Dec 4) is three days into its grace.
DATE = _at(2026, 12, 1)


async def _set(
    factory: Factory,
    user: UUID,
    *,
    on: bool = True,
    period: Period = Period.MONTH,
    plan: Plan | None = None,
) -> None:
    async with factory() as session:
        await SetRenewal(SqlAlchemyBillingStore(session), session).execute(
            user, auto_renew=on, period=period, renewal_plan=plan, now=NOW
        )


async def _renew(
    factory: Factory, user: UUID, *, now: datetime = NOW, prices: Prices = PRICES
) -> RenewalOutcome:
    async with factory() as session:
        return await RenewPlan(SqlAlchemyBillingStore(session), prices, session).execute(user, now)


async def _due(
    factory: Factory,
    plan: Plan = Plan.PRO,
    *,
    balance: str | None = "25",
    until: datetime | None = DATE,
    on: bool = True,
    period: Period = Period.MONTH,
    renewal_plan: Plan | None = None,
) -> UUID:
    """A paid plan whose date has passed, the renewal set, and a balance."""
    user = await _user(factory, plan, until)
    await _set(factory, user, on=on, period=period, plan=renewal_plan)
    if balance is not None:
        await _credit(factory, user, balance, f"tx-{user}")
    return user


async def _rows(factory: Factory, user: UUID, *kinds: str) -> list[dict[str, Any]]:
    return [row for row in await _entries(factory, user) if row["kind"] in kinds]


# --- it renews --------------------------------------------------------------------------


async def test_it_renews_the_plan_in_force_from_the_balance(factory: Factory) -> None:
    user = await _due(factory)

    outcome = await _renew(factory, user)

    assert outcome is RenewalOutcome.RENEWED
    account = await _account(factory, user)
    assert account["balance"] == Decimal("15")
    # From the old date, not from now: paying late gains nothing (D20).
    assert (account["plan"], account["plan_until"]) == ("PRO", _at(2027, 1, 1))
    [row] = await _rows(factory, user, "PURCHASE")
    assert row["amount"] == Decimal("-10")
    assert row["balance_after"] == Decimal("15")
    assert (row["plan"], row["period"], row["automatic"]) == ("PRO", "MONTH", True)
    assert (row["plan_until_before"], row["plan_until_after"]) == (DATE, _at(2027, 1, 1))
    assert row["created_at"] == NOW
    assert (row["network"], row["tx_id"], row["armed_price"]) == (None, None, None)


async def test_a_balance_that_just_covers_it_renews(factory: Factory) -> None:
    user = await _due(factory, balance="10")

    assert await _renew(factory, user) is RenewalOutcome.RENEWED

    assert (await _account(factory, user))["balance"] == Decimal("0")


async def test_it_renews_at_the_period_the_renewal_names(factory: Factory) -> None:
    user = await _due(factory, balance="150", period=Period.YEAR)

    assert await _renew(factory, user) is RenewalOutcome.RENEWED

    account = await _account(factory, user)
    assert account["balance"] == Decimal("50")
    assert account["plan_until"] == _at(2027, 12, 1)
    [row] = await _rows(factory, user, "PURCHASE")
    assert (row["amount"], row["period"]) == (Decimal("-100"), "YEAR")


async def test_it_draws_the_price_of_that_moment(factory: Factory) -> None:
    user = await _due(factory)
    dearer = Prices({**PRICES.table, (Plan.PRO, Period.MONTH): Decimal("12.5")})

    assert await _renew(factory, user, prices=dearer) is RenewalOutcome.RENEWED

    assert (await _account(factory, user))["balance"] == Decimal("12.5")
    [row] = await _rows(factory, user, "PURCHASE")
    assert row["amount"] == Decimal("-12.5")


async def test_it_applies_the_move_down_chosen_for_the_next_period(factory: Factory) -> None:
    user = await _due(factory, Plan.PREMIUM, renewal_plan=Plan.PRO)

    assert await _renew(factory, user) is RenewalOutcome.RENEWED

    account = await _account(factory, user)
    assert (account["plan"], account["plan_until"]) == ("PRO", _at(2027, 1, 1))
    assert account["balance"] == Decimal("15")  # Pro's price, not Premium's
    [row] = await _rows(factory, user, "PURCHASE")
    assert (row["plan"], row["amount"], row["automatic"]) == ("PRO", Decimal("-10"), True)
    # As any purchase, it clears the move down: the next renewal buys the plan now in force.
    assert account["renewal_plan"] is None
    assert (account["auto_renew"], account["renewal_period"]) == (True, "MONTH")


@pytest.mark.parametrize("stored", [Plan.PRO, Plan.PREMIUM], ids=["same-rank", "higher"])
async def test_a_stored_move_down_not_lower_than_the_plan_is_ignored(
    factory: Factory, stored: Plan
) -> None:
    # The admin assigned Pro after the user chose a move down from Premium: the choice stays
    # stored, and it is not a move down from Pro. The renewal buys the plan in force.
    user = await _due(factory, Plan.PREMIUM, renewal_plan=Plan.PRO)
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan = 'PRO' WHERE id = :id"), {"id": user}
        )
        await session.execute(
            text("UPDATE billing_accounts SET renewal_plan = :plan WHERE user_id = :id"),
            {"plan": stored.value, "id": user},
        )
        await session.commit()

    assert await _renew(factory, user) is RenewalOutcome.RENEWED

    account = await _account(factory, user)
    assert account["plan"] == "PRO"
    assert account["balance"] == Decimal("15")
    [row] = await _rows(factory, user, "PURCHASE")
    assert row["plan"] == "PRO"


async def test_it_leaves_the_armed_purchase_in_place(factory: Factory) -> None:
    user = await _due(factory, balance="12")
    await _arm(factory, user, Plan.PREMIUM, Period.MONTH)  # 20 > 12: armed, waiting
    assert (await _account(factory, user))["armed_plan"] == "PREMIUM"

    assert await _renew(factory, user) is RenewalOutcome.RENEWED

    account = await _account(factory, user)
    assert (account["armed_plan"], account["armed_period"]) == ("PREMIUM", "MONTH")
    assert account["balance"] == Decimal("2")


async def test_a_renewal_made_is_not_made_again_before_its_next_date(factory: Factory) -> None:
    user = await _due(factory, balance="25")
    await _renew(factory, user)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["balance"] == Decimal("15")
    assert len(await _rows(factory, user, "PURCHASE")) == 1


# --- it records why it did not ----------------------------------------------------------


async def test_a_balance_that_does_not_cover_it_draws_nothing_and_records_why(
    factory: Factory,
) -> None:
    user = await _due(factory, balance="4")

    outcome = await _renew(factory, user)

    assert outcome is RenewalOutcome.NOT_DONE
    account = await _account(factory, user)
    assert account["balance"] == Decimal("4")
    assert (account["plan"], account["plan_until"]) == ("PRO", DATE)
    assert (account["auto_renew"], account["renewal_plan"]) == (True, None)
    assert await _rows(factory, user, "PURCHASE") == []
    [row] = await _rows(factory, user, "RENEWAL_NOT_DONE")
    assert (row["amount"], row["balance_after"]) == (Decimal("0"), Decimal("4"))
    assert (row["plan"], row["period"], row["armed_price"]) == ("PRO", "MONTH", Decimal("10"))
    assert (row["plan_until_before"], row["plan_until_after"]) == (DATE, None)
    assert (row["automatic"], row["created_at"]) == (True, NOW)
    assert (row["network"], row["tx_id"]) == (None, None)


async def test_the_row_names_the_plan_the_renewal_would_have_bought(factory: Factory) -> None:
    user = await _due(factory, Plan.PREMIUM, balance="8", period=Period.YEAR, renewal_plan=Plan.PRO)

    assert await _renew(factory, user) is RenewalOutcome.NOT_DONE

    [row] = await _rows(factory, user, "RENEWAL_NOT_DONE")
    # Pro for a year (100), the move down chosen: not Premium's 200. The choice stays stored.
    assert (row["plan"], row["period"], row["armed_price"]) == ("PRO", "YEAR", Decimal("100"))
    assert (await _account(factory, user))["renewal_plan"] == "PRO"


async def test_a_date_that_was_tried_is_not_tried_again_even_when_a_payment_would_cover_it(
    factory: Factory,
) -> None:
    user = await _due(factory, balance="4")
    await _renew(factory, user)
    await _credit(factory, user, "30", "tx-later")  # no armed purchase: it only credits

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    account = await _account(factory, user)
    assert (account["balance"], account["plan_until"]) == (Decimal("34"), DATE)
    assert len(await _rows(factory, user, "RENEWAL_NOT_DONE")) == 1
    assert await _rows(factory, user, "PURCHASE") == []


async def test_the_next_date_is_tried_again_after_one_was_not_done(factory: Factory) -> None:
    user = await _due(factory, balance="4")
    await _renew(factory, user)
    # The user renews by hand during the grace: the plan's date moves on.
    await _credit(factory, user, "30", "tx-later")
    await _arm(factory, user, Plan.PRO, Period.MONTH)
    assert (await _account(factory, user))["plan_until"] == _at(2027, 1, 1)
    async with factory() as session:  # and that period ends: the next date comes
        await session.execute(
            text("UPDATE users SET plan_until = :until WHERE id = :id"),
            {"until": _at(2026, 12, 3), "id": user},
        )
        await session.commit()

    assert await _renew(factory, user) is RenewalOutcome.RENEWED

    assert len(await _rows(factory, user, "RENEWAL_NOT_DONE")) == 1


# --- it does nothing --------------------------------------------------------------------


async def _nothing_happened(factory: Factory, user: UUID, before: list[dict[str, Any]]) -> None:
    assert await _entries(factory, user) == before


async def test_a_renewal_that_is_off_does_nothing(factory: Factory) -> None:
    user = await _due(factory, on=False)
    before = await _entries(factory, user)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["plan_until"] == DATE
    await _nothing_happened(factory, user, before)


async def test_a_user_with_no_billing_account_does_nothing(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, DATE)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["plan_until"] == DATE
    assert await _entries(factory, user) == []


async def test_free_does_nothing(factory: Factory) -> None:
    user = await _due(factory, Plan.FREE, until=None)
    before = await _entries(factory, user)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["plan"] == "FREE"
    await _nothing_happened(factory, user, before)


async def test_before_the_plans_date_it_does_nothing(factory: Factory) -> None:
    user = await _due(factory, until=_at(2026, 12, 20))
    before = await _entries(factory, user)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["plan_until"] == _at(2026, 12, 20)
    await _nothing_happened(factory, user, before)


async def test_past_the_grace_it_does_nothing(factory: Factory) -> None:
    # Dec 4 12:00 is past Nov 20 23:59:59 plus seven days: a purchase now is a new plan.
    user = await _due(factory, until=_at(2026, 11, 20))
    before = await _entries(factory, user)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["plan_until"] == _at(2026, 11, 20)
    await _nothing_happened(factory, user, before)


async def test_a_deleted_account_is_not_renewed(factory: Factory) -> None:
    user = await _due(factory)
    await _delete(factory, user)
    before = await _entries(factory, user)

    assert await _renew(factory, user) is RenewalOutcome.SKIPPED

    assert (await _account(factory, user))["plan_until"] == DATE
    await _nothing_happened(factory, user, before)


async def test_the_exact_instant_of_the_date_is_due_and_the_end_of_the_grace_is_not(
    factory: Factory,
) -> None:
    due = await _due(factory)
    late = await _due(factory)

    assert await _renew(factory, due, now=DATE) is RenewalOutcome.RENEWED
    grace_end = _at(2026, 12, 8)
    assert await _renew(factory, late, now=grace_end) is RenewalOutcome.SKIPPED


# --- who is a candidate -----------------------------------------------------------------


async def _candidates(factory: Factory, now: datetime = NOW) -> list[UUID]:
    async with factory() as session:
        return await SqlAlchemyRenewalCandidates(session).candidates(now)


async def test_the_candidates_are_the_users_a_renewal_is_due_for(factory: Factory) -> None:
    due = await _due(factory)
    await _due(factory, on=False)
    await _due(factory, Plan.FREE, until=None)
    await _due(factory, until=_at(2026, 12, 20))
    await _due(factory, until=_at(2026, 11, 20))
    await _delete(factory, await _due(factory))
    tried = await _due(factory, balance="4")
    await _renew(factory, tried)
    await _user(factory, Plan.PRO, DATE)  # no billing account: the renewal is off

    assert await _candidates(factory) == [due]


async def test_a_user_whose_next_date_has_come_is_a_candidate_again(factory: Factory) -> None:
    user = await _due(factory, balance="4")
    await _renew(factory, user)
    assert await _candidates(factory) == []

    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan_until = :until WHERE id = :id"),
            {"until": _at(2026, 12, 3), "id": user},
        )
        await session.commit()

    assert await _candidates(factory) == [user]


# --- the run ----------------------------------------------------------------------------


class _Clock:
    def now(self) -> datetime:
        return NOW


def _run(factory: Factory, prices: Prices = PRICES) -> RenewPlans:
    return RenewPlans(SqlAlchemyPlanRenewals(factory, prices), _Clock())


async def test_a_run_renews_each_user_due_and_counts_what_it_did(factory: Factory) -> None:
    renewed = await _due(factory)
    short = await _due(factory, balance="3")
    off = await _due(factory, on=False)

    report = await _run(factory).execute()

    assert report == RenewalReport(renewed=1, not_done=1, skipped=0, failed=0)
    assert (await _account(factory, renewed))["plan_until"] == _at(2027, 1, 1)
    assert len(await _rows(factory, short, "RENEWAL_NOT_DONE")) == 1
    assert await _rows(factory, off, "PURCHASE", "RENEWAL_NOT_DONE") == []
    # A second run finds nobody: the renewed plan has a new date, the short one was tried.
    assert await _run(factory).execute() == RenewalReport()


async def test_one_users_failure_rolls_back_that_user_alone_and_the_others_go_on(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    # The prices know no Premium, so that user's renewal raises, after the lock is taken.
    broken = await _due(factory, Plan.PREMIUM)
    fine = await _due(factory, Plan.PRO)
    no_premium = Prices({k: v for k, v in PRICES.table.items() if k[0] is not Plan.PREMIUM})
    before = await _entries(factory, broken)

    with caplog.at_level(logging.ERROR):
        report = await _run(factory, no_premium).execute()

    assert report == RenewalReport(renewed=1, failed=1)
    assert (await _account(factory, fine))["plan_until"] == _at(2027, 1, 1)
    broken_account = await _account(factory, broken)
    assert (broken_account["balance"], broken_account["plan_until"]) == (Decimal("25"), DATE)
    assert await _entries(factory, broken) == before
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    message = record.getMessage()
    assert message.startswith("plan renewal: ")
    assert "KeyError" in message
    assert str(broken) not in message and str(fine) not in message
    assert record.exc_info is None


# --- concurrency ------------------------------------------------------------------------


async def test_a_renewal_waits_while_another_operation_holds_the_account_row(
    factory: Factory,
) -> None:
    user = await _due(factory)
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)

    renewal = asyncio.create_task(_renew(factory, user))
    try:
        await _wait_for_a_backend_waiting_on_the_account_lock(factory)
        assert not renewal.done()
        assert await _rows(factory, user, "PURCHASE") == []
    finally:  # a failed assertion must not leave the row held for the fixture's teardown
        await holder.rollback()
        await holder.close()
    assert await asyncio.wait_for(renewal, WAIT_SECONDS) is RenewalOutcome.RENEWED


async def test_a_renewal_racing_a_payment_never_draws_what_the_balance_does_not_hold(
    factory: Factory,
) -> None:
    user = await _due(factory, balance="5")
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)  # both start while the row is held

    renewal = asyncio.create_task(_renew(factory, user))
    payment = asyncio.create_task(_credit(factory, user, "10", "tx-race"))
    try:
        await _wait_for_a_backend_waiting_on_the_account_lock(factory)
        assert not renewal.done() and not payment.done()
    finally:
        await holder.rollback()
        await holder.close()

    outcome, _ = await asyncio.wait_for(asyncio.gather(renewal, payment), WAIT_SECONDS)

    account = await _account(factory, user)
    ledger = [row for row in await _entries(factory, user) if row["kind"] != "PAYMENT"]
    [last] = ledger
    # Whichever ran first, the balance and the rows agree: nothing was drawn twice or
    # from a balance the payment had not yet raised.
    if outcome is RenewalOutcome.RENEWED:
        assert last["kind"] == "PURCHASE"
        assert account["balance"] == Decimal("5")
        assert account["plan_until"] == _at(2027, 1, 1)
    else:
        assert last["kind"] == "RENEWAL_NOT_DONE"
        assert last["balance_after"] == Decimal("5")
        assert account["balance"] == Decimal("15")
        assert account["plan_until"] == DATE
