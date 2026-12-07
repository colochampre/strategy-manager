"""``PlanRenewals`` over the database: one session per read and one per user (paid-plans
PP.5d, D24).

A user's renewal commits when it returns and is rolled back when it raises, since leaving the
session without a commit discards it. No session is shared between users, so a failing one
cannot leave a half-written transaction for the next.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.use_cases import RenewPlan
from strategy_manager.billing.domain.account import RenewalOutcome
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.infrastructure.store import (
    SqlAlchemyBillingStore,
    SqlAlchemyRenewalCandidates,
)


class SqlAlchemyPlanRenewals:
    def __init__(self, factory: async_sessionmaker[AsyncSession], prices: Prices) -> None:
        self._factory = factory
        self._prices = prices

    async def candidates(self, now: datetime) -> list[UUID]:
        async with self._factory() as session:
            return await SqlAlchemyRenewalCandidates(session).candidates(now)

    async def renew(self, user_id: UUID, now: datetime) -> RenewalOutcome:
        async with self._factory() as session:
            return await RenewPlan(SqlAlchemyBillingStore(session), self._prices, session).execute(
                user_id, now
            )
