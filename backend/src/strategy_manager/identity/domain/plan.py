"""The plan of a user (openspec/changes/paid-plans, S3, S5, D6).

A plan other than Free runs until a date and then through a grace of seven days
(PP.4); after that it counts as Free. Free has no date. Until payment exists
the admin assigns a plan by hand, always with a date still to come (D6), or moves
a user back to Free.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class Plan(StrEnum):
    FREE = "FREE"
    PRO = "PRO"
    PREMIUM = "PREMIUM"


@dataclass(frozen=True, slots=True)
class PlanLimits:
    """How many own strategies, and how many subscriptions to other authors'
    strategies, a plan keeps active at once (S3)."""

    strategies: int
    subscriptions: int


class InvalidPlanAssignmentError(ValueError):
    """``reason`` is the code the API answers with."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: How long a paid plan stays in force after its date (paid-plans PP.4, D9).
GRACE = timedelta(days=7)


def grace_until(plan: Plan, until: datetime | None, now: datetime) -> datetime | None:
    """When the grace ends, while ``now`` is inside it: a paid plan whose date has come
    and whose grace has not. ``None`` before the date, after the grace, on Free."""
    if plan is Plan.FREE or until is None or not until <= now < until + GRACE:
        return None
    return until + GRACE


def effective_plan(plan: Plan, until: datetime | None, now: datetime) -> Plan:
    """The plan in force at ``now``: a paid plan runs until its date and then through
    the grace. A paid plan with no date counts as Free: the database refuses one, and
    it must never read as a plan for ever."""
    if plan is Plan.FREE or until is None or now >= until + GRACE:
        return Plan.FREE
    return plan


def check_assignment(plan: Plan, until: datetime | None, now: datetime) -> None:
    """Refuses an assignment the admin cannot make: a paid plan with no date or a
    date that has come, or Free with a date."""
    if plan is Plan.FREE:
        if until is not None:
            raise InvalidPlanAssignmentError("FREE_HAS_NO_END_DATE")
        return
    if until is None:
        raise InvalidPlanAssignmentError("PLAN_NEEDS_AN_END_DATE")
    if until <= now:
        raise InvalidPlanAssignmentError("PLAN_END_DATE_PASSED")
