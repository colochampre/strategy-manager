"""Each plan's two limits are settings (paid-plans S3, D5): Free 2 and 2, Pro 10 and 10,
Premium 25 and 25 by default, changed on the server without a release."""

import pytest

from strategy_manager.identity.domain.plan import Plan, PlanLimits
from strategy_manager.identity.infrastructure.plan_limits import plan_limits
from strategy_manager.shared.config import Settings


def _settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_the_defaults_are_two_ten_and_twenty_five() -> None:
    assert plan_limits(_settings()) == {
        Plan.FREE: PlanLimits(strategies=2, subscriptions=2),
        Plan.PRO: PlanLimits(strategies=10, subscriptions=10),
        Plan.PREMIUM: PlanLimits(strategies=25, subscriptions=25),
    }


def test_each_limit_is_read_from_its_own_setting() -> None:
    settings = _settings(
        plan_free_strategies=1,
        plan_free_subscriptions=3,
        plan_pro_strategies=11,
        plan_pro_subscriptions=12,
        plan_premium_strategies=26,
        plan_premium_subscriptions=27,
    )

    assert plan_limits(settings) == {
        Plan.FREE: PlanLimits(strategies=1, subscriptions=3),
        Plan.PRO: PlanLimits(strategies=11, subscriptions=12),
        Plan.PREMIUM: PlanLimits(strategies=26, subscriptions=27),
    }


def test_a_negative_limit_is_refused() -> None:
    with pytest.raises(ValueError):
        _settings(plan_free_strategies=-1)
