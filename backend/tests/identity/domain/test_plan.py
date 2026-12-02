"""The plan of a user (paid-plans PP.3a, S3, S5, D6).

A plan other than Free runs until a date and counts as Free once that date has
passed (PP.4 adds the grace). The admin assigns a plan with a date still to come,
or moves a user back to Free, which has none.
"""

from datetime import UTC, datetime, timedelta

import pytest

from strategy_manager.identity.domain.plan import (
    InvalidPlanAssignmentError,
    Plan,
    check_assignment,
    effective_plan,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("plan", [Plan.PRO, Plan.PREMIUM])
def test_a_plan_runs_while_its_date_is_ahead(plan: Plan) -> None:
    assert effective_plan(plan, NOW + timedelta(seconds=1), NOW) is plan


@pytest.mark.parametrize("until", [NOW, NOW - timedelta(days=1)])
def test_a_plan_whose_date_has_come_counts_as_free(until: datetime) -> None:
    assert effective_plan(Plan.PREMIUM, until, NOW) is Plan.FREE


def test_free_is_free() -> None:
    assert effective_plan(Plan.FREE, None, NOW) is Plan.FREE


def test_a_paid_plan_with_no_date_counts_as_free() -> None:
    """The database refuses it; read defensively anyway, never as a plan for ever."""
    assert effective_plan(Plan.PRO, None, NOW) is Plan.FREE


@pytest.mark.parametrize(
    ("plan", "until"),
    [
        (Plan.PRO, NOW + timedelta(days=30)),
        (Plan.PREMIUM, NOW + timedelta(days=365)),
        (Plan.FREE, None),
    ],
)
def test_an_assignment_with_a_date_ahead_or_back_to_free_is_accepted(
    plan: Plan, until: datetime | None
) -> None:
    check_assignment(plan, until, NOW)


@pytest.mark.parametrize(
    ("plan", "until", "reason"),
    [
        (Plan.PRO, None, "PLAN_NEEDS_AN_END_DATE"),
        (Plan.PREMIUM, NOW, "PLAN_END_DATE_PASSED"),
        (Plan.PRO, NOW - timedelta(days=1), "PLAN_END_DATE_PASSED"),
        (Plan.FREE, NOW + timedelta(days=30), "FREE_HAS_NO_END_DATE"),
    ],
)
def test_an_assignment_breaking_the_rules_is_refused(
    plan: Plan, until: datetime | None, reason: str
) -> None:
    with pytest.raises(InvalidPlanAssignmentError) as refused:
        check_assignment(plan, until, NOW)

    assert refused.value.reason == reason
