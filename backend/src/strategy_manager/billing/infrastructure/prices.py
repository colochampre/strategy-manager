"""Each paid plan's prices, read from the settings (paid-plans D12)."""

from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.identity.domain.plan import Plan
from strategy_manager.shared.config import Settings


def plan_prices(settings: Settings) -> Prices:
    return Prices(
        {
            (Plan.PRO, Period.MONTH): settings.plan_pro_month_price,
            (Plan.PRO, Period.YEAR): settings.plan_pro_year_price,
            (Plan.PREMIUM, Period.MONTH): settings.plan_premium_month_price,
            (Plan.PREMIUM, Period.YEAR): settings.plan_premium_year_price,
        }
    )
