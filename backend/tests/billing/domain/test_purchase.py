"""What a purchase extends, and what moving up converts (paid-plans D15, D20)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.domain.purchase import (
    BillingRefusal,
    BillingRefusedError,
    Standing,
    check_renewal,
    move_up,
    purchase,
)
from strategy_manager.identity.domain.plan import GRACE, Plan

PRICES = Prices(
    {
        (Plan.PRO, Period.MONTH): Decimal("10"),
        (Plan.PRO, Period.YEAR): Decimal("100"),
        (Plan.PREMIUM, Period.MONTH): Decimal("20"),
        (Plan.PREMIUM, Period.YEAR): Decimal("200"),
    }
)
NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)


def _at(
    year: int, month: int, day: int, hour: int = 23, minute: int = 59, second: int = 59
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def _refusal(call: object) -> BillingRefusal:
    with pytest.raises(BillingRefusedError) as refused:
        call()  # type: ignore[operator]
    return refused.value.refusal


def _buy(standing: Standing, plan: Plan, period: Period, last: Period | None = None) -> Standing:
    return purchase(
        standing=standing, plan=plan, period=period, last_period=last, prices=PRICES, now=NOW
    )


# --- what a purchase extends -------------------------------------------------------------


def test_with_no_plan_in_force_it_counts_from_the_end_of_today() -> None:
    bought = _buy(Standing(Plan.FREE, None), Plan.PRO, Period.MONTH)

    assert bought == Standing(Plan.PRO, _at(2027, 1, 4))


def test_a_year_adds_twelve_months_from_the_end_of_today() -> None:
    assert _buy(Standing(Plan.FREE, None), Plan.PREMIUM, Period.YEAR) == Standing(
        Plan.PREMIUM, _at(2027, 12, 4)
    )


def test_a_plan_past_its_grace_counts_as_no_plan_in_force() -> None:
    lapsed = Standing(Plan.PRO, NOW - GRACE - timedelta(seconds=1))

    assert _buy(lapsed, Plan.PRO, Period.MONTH) == Standing(Plan.PRO, _at(2027, 1, 4))


def test_the_same_plan_running_extends_from_its_date() -> None:
    running = Standing(Plan.PRO, _at(2026, 12, 20))

    assert _buy(running, Plan.PRO, Period.MONTH) == Standing(Plan.PRO, _at(2027, 1, 20))
    assert _buy(running, Plan.PRO, Period.YEAR) == Standing(Plan.PRO, _at(2027, 12, 20))


def test_during_the_grace_it_extends_from_the_old_date_so_paying_late_gains_nothing() -> None:
    old_date = _at(2026, 12, 1)
    assert grace_check(old_date)
    in_grace = Standing(Plan.PRO, old_date)

    assert _buy(in_grace, Plan.PRO, Period.MONTH) == Standing(Plan.PRO, _at(2027, 1, 1))


def grace_check(until: datetime) -> bool:
    return until <= NOW < until + GRACE


def test_during_the_grace_whichever_plan_is_bought_counts_from_the_old_date() -> None:
    in_grace = Standing(Plan.PREMIUM, _at(2026, 12, 1))

    assert _buy(in_grace, Plan.PRO, Period.MONTH) == Standing(Plan.PRO, _at(2027, 1, 1))
    assert _buy(in_grace, Plan.PREMIUM, Period.MONTH) == Standing(Plan.PREMIUM, _at(2027, 1, 1))


def test_the_grace_is_open_at_the_date_itself_and_closed_after_seven_days() -> None:
    at_the_date = Standing(Plan.PRO, NOW)
    assert _buy(at_the_date, Plan.PRO, Period.MONTH) == Standing(Plan.PRO, _at(2027, 1, 4))

    just_open = Standing(Plan.PRO, NOW - GRACE + timedelta(seconds=1))
    assert _buy(just_open, Plan.PRO, Period.MONTH).until == _at(2026, 12, 27)  # from Nov 27's date


def test_a_higher_plan_while_a_lower_one_runs_moves_up_first_and_then_adds_the_period() -> None:
    # 10 days of Pro (to the 14th at 23:59:59, from noon on the 4th) become 5 of Premium at
    # the ratio of the month prices: the 9th. The month is then added to that date.
    running = Standing(Plan.PRO, _at(2026, 12, 14))

    bought = _buy(running, Plan.PREMIUM, Period.MONTH)

    assert bought == Standing(Plan.PREMIUM, _at(2027, 1, 9))


def test_the_move_up_inside_a_purchase_uses_the_period_of_the_last_purchase() -> None:
    running = Standing(Plan.PRO, _at(2026, 12, 14))

    # Year prices are 100 and 200 too: the same ratio, so the same date. A different ratio
    # proves the period is read: make the year price of Premium three times Pro's.
    prices = Prices(
        {
            **PRICES.table,
            (Plan.PREMIUM, Period.YEAR): Decimal("300"),
        }
    )
    by_year = purchase(
        standing=running,
        plan=Plan.PREMIUM,
        period=Period.MONTH,
        last_period=Period.YEAR,
        prices=prices,
        now=NOW,
    )

    # 10d 11:59:59 at 1/3 is 3d 11:59:59.67 from noon on the 4th: the 7th, and then a month.
    assert by_year == Standing(Plan.PREMIUM, _at(2027, 1, 7))


def test_a_lower_plan_while_a_higher_one_runs_is_refused_it_applies_at_the_end_of_the_period() -> (
    None
):
    running = Standing(Plan.PREMIUM, _at(2026, 12, 20))

    assert (
        _refusal(lambda: _buy(running, Plan.PRO, Period.MONTH))
        is BillingRefusal.DOWNGRADE_APPLIES_AT_PERIOD_END
    )


def test_buying_free_is_refused() -> None:
    assert _refusal(lambda: _buy(Standing(Plan.FREE, None), Plan.FREE, Period.MONTH)) is (
        BillingRefusal.PLAN_IS_FREE
    )


# --- moving up ----------------------------------------------------------------------------


def _up(standing: Standing, to: Plan, last: Period | None = None, now: datetime = NOW) -> Standing:
    return move_up(standing=standing, to=to, last_period=last, prices=PRICES, now=now)


def test_ten_days_of_pro_become_five_of_premium() -> None:
    # Exactly ten days left: noon on the 4th to noon on the 14th.
    now = datetime(2026, 12, 4, 23, 59, 59, tzinfo=UTC)
    standing = Standing(Plan.PRO, datetime(2026, 12, 14, 23, 59, 59, tzinfo=UTC))

    moved = _up(standing, Plan.PREMIUM, now=now)

    assert moved == Standing(Plan.PREMIUM, _at(2026, 12, 9))


def test_the_new_date_is_rounded_up_to_the_end_of_its_day() -> None:
    standing = Standing(Plan.PRO, _at(2026, 12, 14))  # 10d 11:59:59 left from NOW

    moved = _up(standing, Plan.PREMIUM)

    # 5d 5:59:59.5 from noon on the 4th is 17:59:59.5 on the 9th: its day's last second.
    assert moved.until == _at(2026, 12, 9)


def test_a_conversion_landing_in_the_next_day_rounds_up_to_that_days_end() -> None:
    standing = Standing(Plan.PRO, _at(2026, 12, 14, 23, 59, 59))
    now = datetime(2026, 12, 5, 0, 30, 0, tzinfo=UTC)  # 9d 23:29:59 left, 4d 23:44:59.5 converted

    moved = _up(standing, Plan.PREMIUM, now=now)

    assert moved.until == _at(2026, 12, 10)  # 00:14:59.5 on the 10th


def test_moving_up_uses_the_ratio_of_the_period_of_the_last_purchase() -> None:
    standing = Standing(Plan.PRO, _at(2026, 12, 14))
    prices = Prices({**PRICES.table, (Plan.PREMIUM, Period.YEAR): Decimal("400")})

    by_year = move_up(
        standing=standing, to=Plan.PREMIUM, last_period=Period.YEAR, prices=prices, now=NOW
    )
    by_month = move_up(standing=standing, to=Plan.PREMIUM, last_period=None, prices=prices, now=NOW)

    assert by_month.until == _at(2026, 12, 9)  # no purchase: a month's prices, 1 to 2
    assert by_year.until == _at(2026, 12, 7)  # 100 to 400: a quarter of 10d 12h is 2d 15h


def test_moving_up_is_refused_on_free() -> None:
    assert (
        _refusal(lambda: _up(Standing(Plan.FREE, None), Plan.PREMIUM))
        is BillingRefusal.PLAN_NOT_RUNNING
    )


def test_moving_up_is_refused_during_the_grace_there_is_no_time_left_to_convert() -> None:
    in_grace = Standing(Plan.PRO, NOW - timedelta(days=1))

    assert _refusal(lambda: _up(in_grace, Plan.PREMIUM)) is BillingRefusal.PLAN_NOT_RUNNING


def test_moving_up_is_refused_after_the_grace() -> None:
    lapsed = Standing(Plan.PRO, NOW - GRACE - timedelta(days=1))

    assert _refusal(lambda: _up(lapsed, Plan.PREMIUM)) is BillingRefusal.PLAN_NOT_RUNNING


def test_moving_up_to_the_same_or_a_lower_plan_is_refused() -> None:
    standing = Standing(Plan.PREMIUM, _at(2026, 12, 14))

    assert _refusal(lambda: _up(standing, Plan.PREMIUM)) is BillingRefusal.NOT_A_MOVE_UP
    assert _refusal(lambda: _up(standing, Plan.PRO)) is BillingRefusal.NOT_A_MOVE_UP
    assert _refusal(lambda: _up(standing, Plan.FREE)) is BillingRefusal.NOT_A_MOVE_UP


# --- the renewal settings -----------------------------------------------------------------


def test_the_renewal_plan_must_be_lower_than_the_plan_in_force() -> None:
    assert _refusal(lambda: check_renewal(in_force=Plan.PRO, renewal_plan=Plan.PRO)) is (
        BillingRefusal.MOVE_UP_APPLIES_AT_ONCE
    )
    assert _refusal(lambda: check_renewal(in_force=Plan.PRO, renewal_plan=Plan.PREMIUM)) is (
        BillingRefusal.MOVE_UP_APPLIES_AT_ONCE
    )
    check_renewal(in_force=Plan.PREMIUM, renewal_plan=Plan.PRO)


def test_no_renewal_plan_is_always_allowed() -> None:
    for plan in Plan:
        check_renewal(in_force=plan, renewal_plan=None)


def test_free_is_not_a_plan_a_renewal_buys() -> None:
    assert _refusal(lambda: check_renewal(in_force=Plan.PREMIUM, renewal_plan=Plan.FREE)) is (
        BillingRefusal.PLAN_IS_FREE
    )
