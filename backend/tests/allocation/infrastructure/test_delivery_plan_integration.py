"""``SqlAlchemyDeliveryPlan`` on real PostgreSQL (paid-plans PP.3b, S4): it asks the plan
standing about the delivery's SUBSCRIPTION, never the delivery or the user, and a delivery
with no row is a fault rather than "within the plan"."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.allocation.infrastructure.delivery_plan import SqlAlchemyDeliveryPlan
from strategy_manager.shared.domain.errors import InvariantViolation
from tests.ledger.infrastructure.conftest import seed_signal
from tests.owner import ensure_delivery
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


@dataclass
class _Standing:
    answer: bool
    asked: list[UUID] = field(default_factory=list)

    async def subscription_out_of_plan(self, subscription_id: UUID) -> bool:
        self.asked.append(subscription_id)
        return self.answer


async def _delivery(factory: Factory) -> UUID:
    strategy_id = await seeds.strategy(factory)
    user_id, pool_id = await seeds.user(factory)
    assert pool_id is not None
    await seeds.subscription(factory, user_id, strategy_id, pool_id, status="ACTIVE")
    signal_id = uuid4()
    await seed_signal(
        factory, signal_id=signal_id, strategy_id=strategy_id, idempotency_key=f"k-{signal_id}"
    )
    async with factory() as session:
        delivery_id = await ensure_delivery(
            session, signal_id=signal_id, strategy_id=strategy_id, user_id=user_id
        )
        await session.commit()
    return delivery_id


@pytest.mark.parametrize("answer", [True, False])
async def test_it_answers_what_the_standing_says_of_the_deliverys_subscription(
    pg_session_factory: Factory, answer: bool
) -> None:
    delivery_id = await _delivery(pg_session_factory)
    standing = _Standing(answer)

    async with pg_session_factory() as session:
        subscription_id = (
            await session.execute(
                text("SELECT subscription_id FROM signal_deliveries WHERE id = :id"),
                {"id": delivery_id},
            )
        ).scalar_one()
        result = await SqlAlchemyDeliveryPlan(session, standing).is_out_of_plan(delivery_id)

    assert result is answer
    assert standing.asked == [subscription_id]


async def test_a_delivery_with_no_row_is_refused_loudly(pg_session_factory: Factory) -> None:
    missing = uuid4()
    standing = _Standing(False)

    async with pg_session_factory() as session:
        with pytest.raises(InvariantViolation, match=str(missing)):
            await SqlAlchemyDeliveryPlan(session, standing).is_out_of_plan(missing)

    assert standing.asked == []
