"""What a purchase extends and what moving up converts (paid-plans D15, D20)."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum

from strategy_manager.billing.domain.period import Period, add_months, end_of_day
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.identity.domain.plan import Plan, effective_plan, grace_until


class BillingRefusal(StrEnum):
    PLAN_IS_FREE = "PLAN_IS_FREE"
    DOWNGRADE_APPLIES_AT_PERIOD_END = "DOWNGRADE_APPLIES_AT_PERIOD_END"
    PLAN_NOT_RUNNING = "PLAN_NOT_RUNNING"
    NOT_A_MOVE_UP = "NOT_A_MOVE_UP"
    MOVE_UP_APPLIES_AT_ONCE = "MOVE_UP_APPLIES_AT_ONCE"
    USER_NOT_FOUND = "USER_NOT_FOUND"
    #: No usable extended key for the network: unset, or one that does not parse (PP.5b).
    NETWORK_NOT_CONFIGURED = "NETWORK_NOT_CONFIGURED"


class BillingRefusedError(Exception):
    """``refusal`` is the code the API answers with."""

    def __init__(self, refusal: BillingRefusal) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal


_RANK = {Plan.FREE: 0, Plan.PRO: 1, Plan.PREMIUM: 2}


def rank(plan: Plan) -> int:
    """Free < Pro < Premium."""
    return _RANK[plan]


@dataclass(frozen=True, slots=True)
class Standing:
    """The stored plan and its date, as the user row keeps them: Free has no date."""

    plan: Plan
    until: datetime | None


def purchase(
    *,
    standing: Standing,
    plan: Plan,
    period: Period,
    last_period: Period | None,
    prices: Prices,
    now: datetime,
) -> Standing:
    """The plan and date buying ``plan`` for ``period`` leaves (D20), or a refusal.

    ``last_period`` is the period of the last purchase, which a move up inside this one
    converts at. The price is not part of the rule: the caller draws it.
    """
    if plan is Plan.FREE:
        raise BillingRefusedError(BillingRefusal.PLAN_IS_FREE)
    if effective_plan(standing.plan, standing.until, now) is Plan.FREE or standing.until is None:
        return Standing(plan, add_months(end_of_day(now), period.months))
    if grace_until(standing.plan, standing.until, now) is not None:
        # Paying late gains nothing: the period counts from the old date, whichever plan.
        return Standing(plan, add_months(standing.until, period.months))
    # The plan runs.
    if rank(plan) < rank(standing.plan):
        raise BillingRefusedError(BillingRefusal.DOWNGRADE_APPLIES_AT_PERIOD_END)
    base = standing
    if rank(plan) > rank(standing.plan):
        base = move_up(standing=standing, to=plan, last_period=last_period, prices=prices, now=now)
    assert base.until is not None
    return Standing(plan, add_months(base.until, period.months))


def move_up(
    *,
    standing: Standing,
    to: Plan,
    last_period: Period | None,
    prices: Prices,
    now: datetime,
) -> Standing:
    """The time left of the plan that runs, converted at the ratio of the two prices of the
    period of the last purchase (a month when there is none) and rounded up to the end of
    its day. Nothing is charged (D15)."""
    until = standing.until
    if until is None or not now < until or standing.plan is Plan.FREE:
        raise BillingRefusedError(BillingRefusal.PLAN_NOT_RUNNING)
    if rank(to) <= rank(standing.plan):
        raise BillingRefusedError(BillingRefusal.NOT_A_MOVE_UP)
    period = last_period or Period.MONTH
    remaining = (until - now) // timedelta(microseconds=1)
    converted = Decimal(remaining) * prices.of(standing.plan, period) / prices.of(to, period)
    micros = int(converted.to_integral_value(rounding=ROUND_CEILING))
    return Standing(to, end_of_day(now + timedelta(microseconds=micros)))


def check_renewal(*, in_force: Plan, renewal_plan: Plan | None) -> None:
    """The plan a renewal buys must be lower than the plan in force: a higher one is a move
    up, which applies at once. ``None`` means the same plan."""
    if renewal_plan is None:
        return
    if renewal_plan is Plan.FREE:
        raise BillingRefusedError(BillingRefusal.PLAN_IS_FREE)
    if rank(renewal_plan) >= rank(in_force):
        raise BillingRefusedError(BillingRefusal.MOVE_UP_APPLIES_AT_ONCE)
