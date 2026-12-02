"""The plan of a user (openspec/changes/paid-plans, S3, S5, D6).

A plan other than Free runs until a date; once the date has come it counts as
Free (PP.4 puts a grace period in between). Free has no date. Until payment exists
the admin assigns a plan by hand, always with a date still to come (D6), or moves
a user back to Free.
"""

from dataclasses import dataclass
from datetime import datetime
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


def effective_plan(plan: Plan, until: datetime | None, now: datetime) -> Plan:
    """The plan in force at ``now``. A paid plan with no date counts as Free: the
    database refuses one, and it must never read as a plan for ever."""
    if plan is Plan.FREE or until is None or until <= now:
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
