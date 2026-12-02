"""``SqlAlchemyDeliveryPlan``: implements ``DeliveryPlanPort`` (paid-plans PP.3b, S4).

A delivery serves one subscription, and the plan ranks subscriptions, not deliveries: this
resolves the delivery's subscription and asks the plan standing about it. A plain read,
taken inside the pool advisory lock and never a row lock (pool lock first, row locks
after, everywhere).
"""

from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.signals.infrastructure.models import SignalDeliveryRow


class SubscriptionStandingPort(Protocol):
    async def subscription_out_of_plan(self, subscription_id: UUID) -> bool: ...


class SqlAlchemyDeliveryPlan:
    """Read-only: this class has no method that writes."""

    def __init__(self, session: AsyncSession, standing: SubscriptionStandingPort) -> None:
        self._session = session
        self._standing = standing

    async def is_out_of_plan(self, delivery_id: UUID) -> bool:
        subscription_id = await self._session.scalar(
            select(SignalDeliveryRow.subscription_id).where(SignalDeliveryRow.id == delivery_id)
        )
        if subscription_id is None:
            raise InvariantViolation(
                f"delivery {delivery_id} has no subscription; an opening cannot run for it"
            )
        return await self._standing.subscription_out_of_plan(subscription_id)
