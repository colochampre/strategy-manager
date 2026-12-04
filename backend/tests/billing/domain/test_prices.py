"""The prices are settings (paid-plans D12): Pro 10 USDT a month and 100 a year, Premium 20
and 200, changed on the server without a release."""

from decimal import Decimal

import pytest

from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.infrastructure.prices import plan_prices
from strategy_manager.identity.domain.plan import Plan
from strategy_manager.shared.config import Settings


def _settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_the_defaults_are_ten_and_twenty_a_month_and_ten_months_a_year() -> None:
    prices = plan_prices(_settings())

    assert prices.of(Plan.PRO, Period.MONTH) == Decimal("10")
    assert prices.of(Plan.PRO, Period.YEAR) == Decimal("100")
    assert prices.of(Plan.PREMIUM, Period.MONTH) == Decimal("20")
    assert prices.of(Plan.PREMIUM, Period.YEAR) == Decimal("200")


def test_each_price_is_read_from_its_own_setting() -> None:
    prices = plan_prices(
        _settings(
            plan_pro_month_price=Decimal("11"),
            plan_pro_year_price=Decimal("111"),
            plan_premium_month_price=Decimal("22"),
            plan_premium_year_price=Decimal("222"),
        )
    )

    assert prices.of(Plan.PRO, Period.MONTH) == Decimal("11")
    assert prices.of(Plan.PRO, Period.YEAR) == Decimal("111")
    assert prices.of(Plan.PREMIUM, Period.MONTH) == Decimal("22")
    assert prices.of(Plan.PREMIUM, Period.YEAR) == Decimal("222")


@pytest.mark.parametrize(
    "name",
    [
        "plan_pro_month_price",
        "plan_pro_year_price",
        "plan_premium_month_price",
        "plan_premium_year_price",
    ],
)
@pytest.mark.parametrize("value", [Decimal("0"), Decimal("-1")])
def test_a_price_that_is_not_above_zero_is_refused(name: str, value: Decimal) -> None:
    with pytest.raises(ValueError):
        _settings(**{name: value})


def test_free_has_no_price() -> None:
    with pytest.raises(KeyError):
        plan_prices(_settings()).of(Plan.FREE, Period.MONTH)
