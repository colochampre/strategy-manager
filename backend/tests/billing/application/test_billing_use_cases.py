"""The billing use cases on real PostgreSQL (paid-plans PP.5a, S8, D14-D16, D20).

A balance is credited once per transaction and drawn only by a purchase the rules of D20
allow; a refusal writes nothing; the armed purchase waits for a credited payment to cover
it. Every operation of one user takes that user's ``billing_accounts`` row first, so two
of them queue: proven with ``pg_locks``-style polling of a waiting backend, never with
``sleep`` as a barrier.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.use_cases import (
    ArmPurchase,
    CancelArmedPurchase,
    CreditOutcome,
    CreditPayment,
    MoveUp,
    PurchaseOutcome,
    SetRenewal,
)
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.domain.purchase import BillingRefusal, BillingRefusedError
from strategy_manager.billing.infrastructure.store import SqlAlchemyBillingStore
from strategy_manager.identity.application.assign_plan import AssignPlan
from strategy_manager.identity.domain.plan import GRACE, Plan
from strategy_manager.identity.infrastructure.plan_assignments import SqlAlchemyPlanAssignments
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
PRICES = Prices(
    {
        (Plan.PRO, Period.MONTH): Decimal("10"),
        (Plan.PRO, Period.YEAR): Decimal("100"),
        (Plan.PREMIUM, Period.MONTH): Decimal("20"),
        (Plan.PREMIUM, Period.YEAR): Decimal("200"),
    }
)
WAIT_SECONDS = 5.0


def _at(
    year: int, month: int, day: int, hour: int = 23, minute: int = 59, second: int = 59
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()
    yield pg_session_factory
    # Nothing bought here may outlive the test in the shared test database.
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()


async def _user(factory: Factory, plan: Plan = Plan.FREE, until: datetime | None = None) -> UUID:
    async with factory() as session:
        user_id = await seed_user(session, f"user-{uuid4()}@example.com")
        await session.execute(
            text("UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id"),
            {"plan": plan.value, "until": until, "id": user_id},
        )
        await session.commit()
    return user_id


async def _arm(
    factory: Factory,
    user: UUID,
    plan: Plan,
    period: Period,
    *,
    now: datetime = NOW,
    prices: Prices = PRICES,
) -> PurchaseOutcome:
    async with factory() as session:
        return await ArmPurchase(SqlAlchemyBillingStore(session), prices, session).execute(
            user, plan, period, now
        )


async def _credit(
    factory: Factory,
    user: UUID,
    amount: str,
    tx_id: str,
    *,
    network: str = "TRON",
    now: datetime = NOW,
    prices: Prices = PRICES,
) -> CreditOutcome:
    async with factory() as session:
        return await CreditPayment(SqlAlchemyBillingStore(session), prices, session).execute(
            user, amount=Decimal(amount), network=network, tx_id=tx_id, now=now
        )


async def _account(factory: Factory, user: UUID) -> dict[str, Any]:
    async with factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT a.balance, a.auto_renew, a.renewal_period, a.renewal_plan, "
                    "a.armed_plan, a.armed_period, u.plan, u.plan_until "
                    "FROM users u LEFT JOIN billing_accounts a ON a.user_id = u.id "
                    "WHERE u.id = :id"
                ),
                {"id": user},
            )
        ).one()
    return dict(row._mapping)


async def _entries(factory: Factory, user: UUID) -> list[dict[str, Any]]:
    async with factory() as session:
        rows = await session.execute(
            text("SELECT * FROM billing_entries WHERE user_id = :id ORDER BY seq"), {"id": user}
        )
        return [dict(row._mapping) for row in rows]


async def _refusal(call: Any) -> BillingRefusal:
    with pytest.raises(BillingRefusedError) as refused:
        await call
    return refused.value.refusal  # type: ignore[no-any-return]


# --- crediting, and the armed purchase ---------------------------------------------------


async def test_a_payment_is_credited_in_full_and_recorded_with_its_network_and_transaction(
    factory: Factory,
) -> None:
    user = await _user(factory)

    outcome = await _credit(factory, user, "4.5", "tx-1")

    assert outcome == CreditOutcome(credited=True, purchased=False)
    assert (await _account(factory, user))["balance"] == Decimal("4.5")
    [entry] = await _entries(factory, user)
    assert (entry["kind"], entry["amount"], entry["balance_after"]) == (
        "PAYMENT",
        Decimal("4.5"),
        Decimal("4.5"),
    )
    assert (entry["network"], entry["tx_id"], entry["created_at"]) == ("TRON", "tx-1", NOW)
    assert entry["automatic"] is False


async def test_the_same_transaction_is_credited_once(factory: Factory) -> None:
    user = await _user(factory)
    await _credit(factory, user, "10", "tx-1")

    again = await _credit(factory, user, "10", "tx-1")

    assert again == CreditOutcome(credited=False, purchased=False)
    assert (await _account(factory, user))["balance"] == Decimal("10")
    assert len(await _entries(factory, user)) == 1


async def test_the_same_transaction_id_on_another_network_is_another_payment(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _credit(factory, user, "10", "tx-1", network="TRON")

    other = await _credit(factory, user, "10", "tx-1", network="BSC")

    assert other.credited is True
    assert (await _account(factory, user))["balance"] == Decimal("20")


@pytest.mark.parametrize("amount", ["0", "-1"])
async def test_a_payment_that_adds_nothing_is_refused_and_writes_nothing(
    factory: Factory, amount: str
) -> None:
    user = await _user(factory)

    with pytest.raises(ValueError):
        await _credit(factory, user, amount, "tx-1")

    assert await _entries(factory, user) == []


async def test_a_purchase_that_the_balance_does_not_cover_is_armed_with_what_is_missing(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _credit(factory, user, "4", "tx-1")

    outcome = await _arm(factory, user, Plan.PRO, Period.MONTH)

    assert outcome == PurchaseOutcome(bought=False, missing=Decimal("6"))
    account = await _account(factory, user)
    assert (account["armed_plan"], account["armed_period"]) == ("PRO", "MONTH")
    assert (account["balance"], account["plan"], account["plan_until"]) == (
        Decimal("4"),
        "FREE",
        None,
    )
    assert len(await _entries(factory, user)) == 1  # the payment alone


async def test_arming_again_replaces_the_armed_purchase(factory: Factory) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.MONTH)

    await _arm(factory, user, Plan.PREMIUM, Period.YEAR)

    account = await _account(factory, user)
    assert (account["armed_plan"], account["armed_period"]) == ("PREMIUM", "YEAR")


async def test_a_short_payment_keeps_the_purchase_armed_and_the_one_that_covers_it_buys_it(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.MONTH)

    short = await _credit(factory, user, "4", "tx-1", now=NOW)
    assert short == CreditOutcome(credited=True, purchased=False)
    account = await _account(factory, user)
    assert (account["balance"], account["armed_plan"], account["plan"]) == (
        Decimal("4"),
        "PRO",
        "FREE",
    )

    later = NOW + timedelta(minutes=5)
    covering = await _credit(factory, user, "7", "tx-2", now=later)

    assert covering == CreditOutcome(credited=True, purchased=True)
    account = await _account(factory, user)
    assert account["balance"] == Decimal("1")
    assert (account["armed_plan"], account["armed_period"]) == (None, None)
    assert (account["plan"], account["plan_until"]) == ("PRO", _at(2027, 1, 4))
    payments, purchase = (await _entries(factory, user))[1], (await _entries(factory, user))[2]
    assert payments["balance_after"] == Decimal("11")
    assert (purchase["kind"], purchase["amount"], purchase["balance_after"]) == (
        "PURCHASE",
        Decimal("-10"),
        Decimal("1"),
    )
    assert (purchase["plan"], purchase["period"], purchase["automatic"]) == ("PRO", "MONTH", False)
    assert (purchase["plan_until_before"], purchase["plan_until_after"]) == (None, _at(2027, 1, 4))
    assert purchase["created_at"] == later


async def test_a_balance_that_already_covers_the_price_buys_at_once_and_arms_nothing(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _credit(factory, user, "25", "tx-1")

    outcome = await _arm(factory, user, Plan.PRO, Period.MONTH)

    assert outcome == PurchaseOutcome(bought=True, missing=Decimal(0))
    account = await _account(factory, user)
    assert account["balance"] == Decimal("15")
    assert (account["armed_plan"], account["armed_period"]) == (None, None)
    assert (account["plan"], account["plan_until"]) == ("PRO", _at(2027, 1, 4))


async def test_a_price_covered_exactly_leaves_a_balance_of_zero(factory: Factory) -> None:
    user = await _user(factory)
    await _credit(factory, user, "100", "tx-1")

    outcome = await _arm(factory, user, Plan.PRO, Period.YEAR)

    assert outcome.bought is True
    assert (await _account(factory, user))["balance"] == Decimal("0")
    assert (await _account(factory, user))["plan_until"] == _at(2027, 12, 4)


async def test_buying_draws_the_price_at_the_moment_of_buying(factory: Factory) -> None:
    user = await _user(factory)
    await _credit(factory, user, "30", "tx-1")
    dearer = Prices({**PRICES.table, (Plan.PRO, Period.MONTH): Decimal("12.5")})

    await _arm(factory, user, Plan.PRO, Period.MONTH, prices=dearer)

    assert (await _account(factory, user))["balance"] == Decimal("17.5")


async def test_a_purchase_clears_the_move_down_chosen_before(factory: Factory) -> None:
    user = await _user(factory, Plan.PREMIUM, _at(2026, 12, 20))
    async with factory() as session:
        await SetRenewal(SqlAlchemyBillingStore(session), session).execute(
            user, auto_renew=True, period=Period.YEAR, renewal_plan=Plan.PRO, now=NOW
        )
    assert (await _account(factory, user))["renewal_plan"] == "PRO"
    await _credit(factory, user, "20", "tx-1")

    await _arm(factory, user, Plan.PREMIUM, Period.MONTH)

    account = await _account(factory, user)
    assert account["renewal_plan"] is None
    # What else was chosen stays: the renewal is still on, for a year.
    assert (account["auto_renew"], account["renewal_period"]) == (True, "YEAR")


async def test_arming_without_buying_keeps_the_move_down(factory: Factory) -> None:
    user = await _user(factory, Plan.PREMIUM, _at(2026, 12, 20))
    async with factory() as session:
        await SetRenewal(SqlAlchemyBillingStore(session), session).execute(
            user, auto_renew=False, period=Period.MONTH, renewal_plan=Plan.PRO, now=NOW
        )

    await _arm(factory, user, Plan.PREMIUM, Period.MONTH)  # no balance: armed only

    assert (await _account(factory, user))["renewal_plan"] == "PRO"


# --- what a purchase extends, end to end --------------------------------------------------


async def test_the_same_plan_running_extends_from_its_date(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 20))
    await _credit(factory, user, "10", "tx-1")

    await _arm(factory, user, Plan.PRO, Period.MONTH)

    account = await _account(factory, user)
    assert account["plan_until"] == _at(2027, 1, 20)
    purchase = (await _entries(factory, user))[-1]
    assert (purchase["plan_until_before"], purchase["plan_until_after"]) == (
        _at(2026, 12, 20),
        _at(2027, 1, 20),
    )


async def test_during_the_grace_it_extends_from_the_old_date(factory: Factory) -> None:
    old_date = _at(2026, 12, 1)
    assert old_date <= NOW < old_date + GRACE
    user = await _user(factory, Plan.PREMIUM, old_date)
    await _credit(factory, user, "10", "tx-1")

    await _arm(factory, user, Plan.PRO, Period.MONTH)

    account = await _account(factory, user)
    assert (account["plan"], account["plan_until"]) == ("PRO", _at(2027, 1, 1))


async def test_past_the_grace_it_counts_from_the_end_of_today(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, NOW - GRACE - timedelta(seconds=1))
    await _credit(factory, user, "10", "tx-1")

    await _arm(factory, user, Plan.PRO, Period.MONTH)

    assert (await _account(factory, user))["plan_until"] == _at(2027, 1, 4)


async def test_a_higher_plan_while_a_lower_one_runs_moves_up_and_then_adds_the_period(
    factory: Factory,
) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 14))
    await _credit(factory, user, "20", "tx-1")

    await _arm(factory, user, Plan.PREMIUM, Period.MONTH)

    account = await _account(factory, user)
    assert (account["plan"], account["plan_until"]) == ("PREMIUM", _at(2027, 1, 9))
    assert account["balance"] == Decimal("0")
    purchase = (await _entries(factory, user))[-1]
    assert purchase["amount"] == Decimal("-20")  # the whole price: a move up charges nothing


async def test_a_lower_plan_while_a_higher_one_runs_is_refused_and_arms_nothing(
    factory: Factory,
) -> None:
    user = await _user(factory, Plan.PREMIUM, _at(2026, 12, 20))
    await _credit(factory, user, "50", "tx-1")

    refusal = await _refusal(_arm(factory, user, Plan.PRO, Period.MONTH))

    assert refusal is BillingRefusal.DOWNGRADE_APPLIES_AT_PERIOD_END
    account = await _account(factory, user)
    assert (account["balance"], account["armed_plan"], account["plan"]) == (
        Decimal("50"),
        None,
        "PREMIUM",
    )
    assert len(await _entries(factory, user)) == 1


async def test_buying_free_is_refused(factory: Factory) -> None:
    user = await _user(factory)

    assert await _refusal(_arm(factory, user, Plan.FREE, Period.MONTH)) is (
        BillingRefusal.PLAN_IS_FREE
    )
    assert (await _account(factory, user))["armed_plan"] is None


async def test_an_unknown_user_is_refused(factory: Factory) -> None:
    assert await _refusal(_arm(factory, uuid4(), Plan.PRO, Period.MONTH)) is (
        BillingRefusal.USER_NOT_FOUND
    )


async def test_a_deleted_user_is_refused_and_gets_no_account(factory: Factory) -> None:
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

    assert await _refusal(_arm(factory, user, Plan.PRO, Period.MONTH)) is (
        BillingRefusal.USER_NOT_FOUND
    )
    async with factory() as session:
        count = (await session.execute(text("SELECT count(*) FROM billing_accounts"))).scalar_one()
    assert count == 0


async def test_the_armed_purchase_the_rules_now_refuse_stays_armed_and_is_logged(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.MONTH)
    # Meanwhile the user's plan became a higher one that runs (the admin assigned it).
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan = 'PREMIUM', plan_until = :until WHERE id = :id"),
            {"until": _at(2026, 12, 20), "id": user},
        )
        await session.commit()

    with caplog.at_level(logging.WARNING, logger="strategy_manager.billing"):
        outcome = await _credit(factory, user, "10", "tx-1")

    assert outcome == CreditOutcome(credited=True, purchased=False)
    account = await _account(factory, user)
    assert (account["balance"], account["armed_plan"], account["plan"]) == (
        Decimal("10"),
        "PRO",
        "PREMIUM",
    )
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "DOWNGRADE_APPLIES_AT_PERIOD_END" in warnings[0].getMessage()
    assert str(user) not in warnings[0].getMessage()
    assert "10" not in warnings[0].getMessage().replace("DOWNGRADE_APPLIES_AT_PERIOD_END", "")


async def test_cancelling_the_armed_purchase_clears_it_and_says_whether_there_was_one(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.MONTH)

    async with factory() as session:
        had = await CancelArmedPurchase(SqlAlchemyBillingStore(session), session).execute(user, NOW)
    async with factory() as session:
        again = await CancelArmedPurchase(SqlAlchemyBillingStore(session), session).execute(
            user, NOW
        )

    assert (had, again) == (True, False)
    account = await _account(factory, user)
    assert (account["armed_plan"], account["armed_period"]) == (None, None)


# --- moving up ---------------------------------------------------------------------------


async def _move_up(
    factory: Factory, user: UUID, plan: Plan, *, now: datetime = NOW, prices: Prices = PRICES
) -> Any:
    async with factory() as session:
        return await MoveUp(SqlAlchemyBillingStore(session), prices, session).execute(
            user, plan, now
        )


async def test_moving_up_converts_the_time_left_and_charges_nothing(factory: Factory) -> None:
    now = datetime(2026, 12, 4, 23, 59, 59, tzinfo=UTC)
    user = await _user(factory, Plan.PRO, _at(2026, 12, 14))  # exactly ten days left
    await _credit(factory, user, "3", "tx-1", now=now)

    moved = await _move_up(factory, user, Plan.PREMIUM, now=now)

    assert (moved.plan, moved.until) == (Plan.PREMIUM, _at(2026, 12, 9))  # five of Premium
    account = await _account(factory, user)
    assert (account["plan"], account["plan_until"], account["balance"]) == (
        "PREMIUM",
        _at(2026, 12, 9),
        Decimal("3"),
    )
    entry = (await _entries(factory, user))[-1]
    assert (entry["kind"], entry["amount"], entry["balance_after"]) == (
        "MOVE_UP",
        Decimal("0"),
        Decimal("3"),
    )
    assert (entry["plan"], entry["period"]) == ("PREMIUM", "MONTH")
    assert (entry["plan_until_before"], entry["plan_until_after"]) == (
        _at(2026, 12, 14),
        _at(2026, 12, 9),
    )


async def test_moving_up_rounds_the_new_date_up_to_the_end_of_its_day(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 14))  # 10d 11:59:59 left from noon

    moved = await _move_up(factory, user, Plan.PREMIUM)

    assert moved.until == _at(2026, 12, 9)


async def test_moving_up_uses_the_period_of_the_last_purchase(factory: Factory) -> None:
    prices = Prices({**PRICES.table, (Plan.PREMIUM, Period.YEAR): Decimal("400")})
    user = await _user(factory)
    await _credit(factory, user, "100", "tx-1", prices=prices)
    await _arm(factory, user, Plan.PRO, Period.YEAR, prices=prices)  # until 2027-12-04

    moved = await _move_up(factory, user, Plan.PREMIUM, prices=prices)

    # A year of Pro (100) is a quarter of a year of Premium (400) at the year's prices.
    assert moved.until < _at(2027, 3, 10)
    assert moved.until > _at(2027, 2, 20)


async def test_moving_up_a_plan_the_admin_assigned_after_a_purchase_converts_at_a_month(
    factory: Factory,
) -> None:
    # D20: "a month when the plan was assigned by the admin", even after a year bought
    # long before. At these prices a month converts at 1/2 and a year at 1/4.
    prices = Prices({**PRICES.table, (Plan.PREMIUM, Period.YEAR): Decimal("400")})
    long_ago = datetime(2025, 1, 1, 12, tzinfo=UTC)
    user = await _user(factory)
    await _credit(factory, user, "100", "tx-1", now=long_ago, prices=prices)
    assert (await _arm(factory, user, Plan.PRO, Period.YEAR, now=long_ago, prices=prices)).bought
    now = datetime(2026, 12, 4, 23, 59, 59, tzinfo=UTC)
    async with factory() as session:  # ten days of Pro, assigned by the admin
        await AssignPlan(SqlAlchemyPlanAssignments(session), session).execute(
            admin_id=user, user_id=user, plan=Plan.PRO, until=_at(2026, 12, 14), now=now
        )

    moved = await _move_up(factory, user, Plan.PREMIUM, now=now, prices=prices)

    assert moved.until == _at(2026, 12, 9)  # five days, at the month's ratio


async def test_moving_up_clears_the_move_down_chosen_before(factory: Factory) -> None:
    user = await _user(factory, Plan.PREMIUM, _at(2026, 12, 20))
    async with factory() as session:
        await SetRenewal(SqlAlchemyBillingStore(session), session).execute(
            user, auto_renew=True, period=Period.MONTH, renewal_plan=Plan.PRO, now=NOW
        )
    async with factory() as session:  # a Pro plan to move up from
        await session.execute(text("UPDATE users SET plan = 'PRO' WHERE id = :id"), {"id": user})
        await session.commit()

    await _move_up(factory, user, Plan.PREMIUM)

    assert (await _account(factory, user))["renewal_plan"] is None


async def test_moving_up_cancels_an_armed_purchase_of_the_plan_left_behind(
    factory: Factory,
) -> None:
    # ex25: the purchase armed for the lower plan would be refused once the higher one runs,
    # and stay armed for good, so the move up cancels it in the same transaction.
    user = await _user(factory, Plan.PRO, _at(2026, 12, 20))
    assert not (await _arm(factory, user, Plan.PRO, Period.YEAR)).bought

    await _move_up(factory, user, Plan.PREMIUM)

    account = await _account(factory, user)
    assert (account["plan"], account["armed_plan"], account["armed_period"]) == (
        "PREMIUM",
        None,
        None,
    )


async def test_moving_up_keeps_an_armed_purchase_of_the_plan_moved_to(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 20))
    assert not (await _arm(factory, user, Plan.PREMIUM, Period.YEAR)).bought

    await _move_up(factory, user, Plan.PREMIUM)

    account = await _account(factory, user)
    assert (account["plan"], account["armed_plan"], account["armed_period"]) == (
        "PREMIUM",
        "PREMIUM",
        "YEAR",
    )


async def test_moving_up_on_free_is_refused_and_writes_nothing(factory: Factory) -> None:
    user = await _user(factory)

    assert await _refusal(_move_up(factory, user, Plan.PREMIUM)) is BillingRefusal.PLAN_NOT_RUNNING
    assert await _entries(factory, user) == []


async def test_moving_up_during_the_grace_is_refused_and_writes_nothing(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 1))

    assert await _refusal(_move_up(factory, user, Plan.PREMIUM)) is BillingRefusal.PLAN_NOT_RUNNING
    account = await _account(factory, user)
    assert (account["plan"], account["plan_until"]) == ("PRO", _at(2026, 12, 1))
    assert await _entries(factory, user) == []


async def test_moving_to_the_same_plan_is_refused(factory: Factory) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 14))

    assert await _refusal(_move_up(factory, user, Plan.PRO)) is BillingRefusal.NOT_A_MOVE_UP


# --- the renewal settings ----------------------------------------------------------------


async def _set_renewal(
    factory: Factory, user: UUID, *, auto_renew: bool, period: Period, plan: Plan | None
) -> None:
    async with factory() as session:
        await SetRenewal(SqlAlchemyBillingStore(session), session).execute(
            user, auto_renew=auto_renew, period=period, renewal_plan=plan, now=NOW
        )


async def test_the_renewal_is_off_by_default_with_a_month_as_its_period(factory: Factory) -> None:
    user = await _user(factory)
    await _credit(factory, user, "1", "tx-1")  # creates the account

    account = await _account(factory, user)

    assert (account["auto_renew"], account["renewal_period"], account["renewal_plan"]) == (
        False,
        "MONTH",
        None,
    )


async def test_the_renewal_settings_are_saved_and_turned_off_again(factory: Factory) -> None:
    user = await _user(factory, Plan.PREMIUM, _at(2026, 12, 20))

    await _set_renewal(factory, user, auto_renew=True, period=Period.YEAR, plan=Plan.PRO)
    on = await _account(factory, user)
    await _set_renewal(factory, user, auto_renew=False, period=Period.YEAR, plan=None)
    off = await _account(factory, user)

    assert (on["auto_renew"], on["renewal_period"], on["renewal_plan"]) == (True, "YEAR", "PRO")
    assert (off["auto_renew"], off["renewal_period"], off["renewal_plan"]) == (
        False,
        "YEAR",
        None,
    )


@pytest.mark.parametrize("renewal_plan", [Plan.PRO, Plan.PREMIUM])
async def test_the_renewal_plan_must_be_lower_than_the_plan_in_force(
    factory: Factory, renewal_plan: Plan
) -> None:
    user = await _user(factory, Plan.PRO, _at(2026, 12, 20))

    refusal = await _refusal(
        _set_renewal(factory, user, auto_renew=True, period=Period.MONTH, plan=renewal_plan)
    )

    assert refusal is BillingRefusal.MOVE_UP_APPLIES_AT_ONCE
    assert (await _account(factory, user))["auto_renew"] is None  # nothing was written


async def test_the_plan_in_force_counts_during_the_grace(factory: Factory) -> None:
    user = await _user(factory, Plan.PREMIUM, _at(2026, 12, 1))

    await _set_renewal(factory, user, auto_renew=True, period=Period.MONTH, plan=Plan.PRO)

    assert (await _account(factory, user))["renewal_plan"] == "PRO"


# --- concurrency -------------------------------------------------------------------------


async def _wait_for_a_backend_waiting_on_the_account_lock(factory: Factory) -> None:
    """Polls ``pg_stat_activity`` for a backend blocked on a lock whose statement reads
    ``billing_accounts``: the second operation, parked on the first's row lock."""
    deadline = asyncio.get_running_loop().time() + WAIT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        async with factory() as session:
            waiting = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                        "AND wait_event_type = 'Lock' AND query ILIKE '%billing_accounts%'"
                    )
                )
            ).scalar_one()
        if waiting:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("no operation is waiting on the billing_accounts row lock")


async def test_a_second_arm_waits_while_the_first_holds_the_account_row(factory: Factory) -> None:
    user = await _user(factory)
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)  # the first operation, mid-transaction

    second = asyncio.create_task(_arm(factory, user, Plan.PRO, Period.MONTH))
    await _wait_for_a_backend_waiting_on_the_account_lock(factory)
    assert not second.done()

    await holder.rollback()
    await holder.close()
    outcome = await asyncio.wait_for(second, WAIT_SECONDS)
    assert outcome.bought is False


async def test_a_credit_waits_while_another_operation_holds_the_account_row(
    factory: Factory,
) -> None:
    user = await _user(factory)
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)

    credit = asyncio.create_task(_credit(factory, user, "10", "tx-1"))
    await _wait_for_a_backend_waiting_on_the_account_lock(factory)
    assert not credit.done()
    assert await _entries(factory, user) == []

    await holder.rollback()
    await holder.close()
    assert (await asyncio.wait_for(credit, WAIT_SECONDS)).credited is True


async def test_two_credits_of_one_transaction_at_once_credit_it_once(factory: Factory) -> None:
    user = await _user(factory)
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)  # both start while the row is held

    first = asyncio.create_task(_credit(factory, user, "10", "tx-1"))
    second = asyncio.create_task(_credit(factory, user, "10", "tx-1"))
    await _wait_for_a_backend_waiting_on_the_account_lock(factory)
    assert not first.done() and not second.done()
    await holder.rollback()
    await holder.close()

    outcomes = await asyncio.wait_for(asyncio.gather(first, second), WAIT_SECONDS)

    assert sorted(outcome.credited for outcome in outcomes) == [False, True]
    assert (await _account(factory, user))["balance"] == Decimal("10")
    assert len(await _entries(factory, user)) == 1


async def test_the_balance_is_never_drawn_twice_by_two_purchases_at_once(factory: Factory) -> None:
    user = await _user(factory)
    await _credit(factory, user, "10", "tx-1")  # covers one month of Pro, not two
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)

    first = asyncio.create_task(_arm(factory, user, Plan.PRO, Period.MONTH))
    second = asyncio.create_task(_arm(factory, user, Plan.PRO, Period.MONTH))
    await _wait_for_a_backend_waiting_on_the_account_lock(factory)
    await holder.rollback()
    await holder.close()

    outcomes = await asyncio.wait_for(asyncio.gather(first, second), WAIT_SECONDS)

    assert sorted(outcome.bought for outcome in outcomes) == [False, True]
    account = await _account(factory, user)
    assert account["balance"] == Decimal("0")
    assert account["plan_until"] == _at(2027, 1, 4)
    assert (account["armed_plan"], account["armed_period"]) == ("PRO", "MONTH")


# --- a payment to a deleted account, and what a payment arrived against (PP.5c) -----------


async def _delete(factory: Factory, user: UUID) -> None:
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "display_name = NULL, deleted_at = now() WHERE id = :id"
            ),
            {"id": user},
        )
        await session.commit()


async def test_a_payment_to_a_deleted_account_is_recorded_and_buys_nothing(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.MONTH)  # armed, and the payment would cover it
    await _delete(factory, user)

    outcome = await _credit(factory, user, "25", "tx-1")

    assert outcome == CreditOutcome(credited=True, purchased=False)
    account = await _account(factory, user)
    assert (account["balance"], account["plan"], account["plan_until"]) == (
        Decimal("25"),
        "FREE",
        None,
    )
    [entry] = await _entries(factory, user)
    assert (entry["kind"], entry["amount"], entry["network"], entry["tx_id"]) == (
        "PAYMENT",
        Decimal("25"),
        "TRON",
        "tx-1",
    )


async def test_a_payment_to_a_deleted_account_is_credited_once(factory: Factory) -> None:
    user = await _user(factory)
    await _delete(factory, user)
    await _credit(factory, user, "10", "tx-1")

    again = await _credit(factory, user, "10", "tx-1")

    assert again == CreditOutcome(credited=False, purchased=False)
    assert (await _account(factory, user))["balance"] == Decimal("10")
    assert len(await _entries(factory, user)) == 1


async def test_a_payment_to_a_user_that_does_not_exist_is_still_refused(factory: Factory) -> None:
    with pytest.raises(BillingRefusedError) as refused:
        await _credit(factory, uuid4(), "10", "tx-1")

    assert refused.value.refusal is BillingRefusal.USER_NOT_FOUND


async def test_a_payment_remembers_the_purchase_it_arrived_against(factory: Factory) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.YEAR)

    await _credit(factory, user, "40", "tx-1")

    [payment] = await _entries(factory, user)
    assert (payment["plan"], payment["period"]) == ("PRO", "YEAR")


async def test_a_payment_with_no_purchase_armed_remembers_none(factory: Factory) -> None:
    user = await _user(factory)

    await _credit(factory, user, "40", "tx-1")

    [payment] = await _entries(factory, user)
    assert (payment["plan"], payment["period"]) == (None, None)


async def test_the_payment_that_buys_the_plan_is_followed_by_its_purchase_in_the_same_instant(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _arm(factory, user, Plan.PRO, Period.MONTH)

    await _credit(factory, user, "10", "tx-1")

    payment, purchase = await _entries(factory, user)
    assert (payment["plan"], payment["period"]) == ("PRO", "MONTH")
    assert purchase["kind"] == "PURCHASE"
    assert purchase["created_at"] == payment["created_at"]
    assert purchase["seq"] > payment["seq"]
