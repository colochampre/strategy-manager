"""The admin assigns a plan by hand (openspec/changes/paid-plans, PP.3a, D6).

Until payment exists (PP.5) the admin is the only way onto a plan other than
Free. It is the same "plan until a date" a payment buys: always with an end date
still to come, so PP.4's grace and PP.5's extension apply to it unchanged. Moving a
user back to Free takes no date. Every assignment is recorded, the move back to
Free included, in the same transaction as the plan it sets.

Raising a plan only allows more, and lowering one cannot race an opening in
flight: the plan is set by an UPDATE of the user row, which waits for an opening
that holds that row ``FOR SHARE`` until its reservation commits.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from strategy_manager.identity.application.ports import CommitPort, PlanAssignmentPort
from strategy_manager.identity.domain.plan import Plan, check_assignment


class PlanAssignmentRefusal(StrEnum):
    USER_NOT_FOUND = "USER_NOT_FOUND"


class PlanAssignmentRefusedError(Exception):
    def __init__(self, refusal: PlanAssignmentRefusal) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal


class AssignPlan:
    def __init__(self, plans: PlanAssignmentPort, commit: CommitPort) -> None:
        self._plans = plans
        self._commit = commit

    async def execute(
        self,
        *,
        admin_id: UUID,
        user_id: UUID,
        plan: Plan,
        until: datetime | None,
        now: datetime,
    ) -> None:
        """Raises ``InvalidPlanAssignmentError`` for an assignment the rules refuse,
        and ``PlanAssignmentRefusedError`` for an unknown or deleted user. Either way
        nothing is written."""
        check_assignment(plan, until, now)
        if not await self._plans.set_plan(user_id, plan, until):
            raise PlanAssignmentRefusedError(PlanAssignmentRefusal.USER_NOT_FOUND)
        await self._plans.record(user_id, plan, until, admin_id, now)
        await self._commit.commit()
