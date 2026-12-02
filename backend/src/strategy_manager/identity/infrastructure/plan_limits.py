"""Each plan's limits, read from the settings (paid-plans S3, D5)."""

from collections.abc import Mapping

from strategy_manager.identity.domain.plan import Plan, PlanLimits
from strategy_manager.shared.config import Settings


def plan_limits(settings: Settings) -> Mapping[Plan, PlanLimits]:
    return {
        Plan.FREE: PlanLimits(settings.plan_free_strategies, settings.plan_free_subscriptions),
        Plan.PRO: PlanLimits(settings.plan_pro_strategies, settings.plan_pro_subscriptions),
        Plan.PREMIUM: PlanLimits(
            settings.plan_premium_strategies, settings.plan_premium_subscriptions
        ),
    }
