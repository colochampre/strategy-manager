"""``PlanAssignmentPort`` over ``users`` and ``plan_assignments`` (migration 0053)."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.domain.plan import Plan
from strategy_manager.identity.infrastructure.models import PlanAssignmentRow, UserRow


class SqlAlchemyPlanAssignments:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def set_plan(self, user_id: UUID, plan: Plan, until: datetime | None) -> bool:
        result = await self._session.execute(
            update(UserRow)
            .where(UserRow.id == user_id, UserRow.deleted_at.is_(None))
            .values(plan=plan.value, plan_until=until)
            .returning(UserRow.id)
        )
        return result.first() is not None

    async def record(
        self,
        user_id: UUID,
        plan: Plan,
        until: datetime | None,
        assigned_by: UUID,
        now: datetime,
    ) -> None:
        await self._session.execute(
            insert(PlanAssignmentRow).values(
                id=uuid4(),
                user_id=user_id,
                plan=plan.value,
                plan_until=until,
                assigned_by=assigned_by,
                assigned_at=now,
            )
        )
