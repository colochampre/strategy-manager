"""What a user's plan keeps active, read on real PostgreSQL (paid-plans S3, S4, PP.3b).

"Out of plan" is computed, never stored: an author's active strategies, and a user's
active subscriptions to other authors' strategies, are ranked by creation, and the ones
past the limit of the plan in force are out. The author's own subscription never counts,
an archived or disabled strategy and a subscription that is leaving or ended count for
nothing, and the admin has no limit.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.identity.domain.plan import Plan, PlanLimits
from strategy_manager.identity.infrastructure.plan_standing import SqlAlchemyPlanStanding
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
ADMIN_EMAIL = "plan-standing-admin@example.com"
LIMITS = {
    Plan.FREE: PlanLimits(strategies=2, subscriptions=2),
    Plan.PRO: PlanLimits(strategies=3, subscriptions=3),
    Plan.PREMIUM: PlanLimits(strategies=4, subscriptions=4),
}

Factory = async_sessionmaker[AsyncSession]


class _FixedClock:
    def now(self) -> datetime:
        return NOW


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    yield pg_session_factory


async def _standing(session: AsyncSession) -> SqlAlchemyPlanStanding:
    return SqlAlchemyPlanStanding(session, LIMITS, ADMIN_EMAIL, _FixedClock())


async def _set(factory: Factory, sql: str, **params: object) -> None:
    async with factory() as session:
        await session.execute(text(sql), params)
        await session.commit()


async def _strategies(factory: Factory, author_id: UUID, count: int) -> list[UUID]:
    """``count`` enabled strategies of ``author_id``, created a minute apart, oldest first."""
    ids = []
    for index in range(count):
        strategy_id = await seeds.strategy(factory, author_id=author_id)
        await _set(
            factory,
            "UPDATE strategies SET created_at = :at WHERE id = :id",
            at=NOW - timedelta(days=30) + timedelta(minutes=index),
            id=strategy_id,
        )
        ids.append(strategy_id)
    return ids


async def _plan(factory: Factory, user_id: UUID, plan: Plan, until: datetime | None) -> None:
    await _set(
        factory,
        "UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id",
        plan=plan.value,
        until=until,
        id=user_id,
    )


async def test_on_free_the_two_oldest_active_strategies_are_in_plan_and_the_third_is_out(
    factory: Factory,
) -> None:
    author, _ = await seeds.user(factory)
    first, second, third = await _strategies(factory, author, 3)

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.limits_of(author) == LIMITS[Plan.FREE]
        assert await standing.active_strategies(author) == 3
        assert [await standing.strategy_out_of_plan(s) for s in (first, second, third)] == [
            False,
            False,
            True,
        ]


async def test_a_disabled_or_archived_strategy_counts_for_nothing(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    disabled, archived, first, second = await _strategies(factory, author, 4)
    await _set(factory, "UPDATE strategies SET enabled = false WHERE id = :id", id=disabled)
    await _set(
        factory,
        "UPDATE strategies SET enabled = false, archived_at = now() WHERE id = :id",
        id=archived,
    )

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.active_strategies(author) == 2
        assert not await standing.strategy_out_of_plan(first)
        assert not await standing.strategy_out_of_plan(second)
        # Not active, so not this rule's to refuse: the strategy opens nothing anyway.
        assert not await standing.strategy_out_of_plan(disabled)


async def test_a_paid_plan_keeps_more_until_its_date_and_counts_as_free_after(
    factory: Factory,
) -> None:
    author, _ = await seeds.user(factory)
    *_, third = await _strategies(factory, author, 3)

    await _plan(factory, author, Plan.PRO, NOW + timedelta(days=1))
    async with factory() as session:
        standing = await _standing(session)
        assert await standing.limits_of(author) == LIMITS[Plan.PRO]
        assert not await standing.strategy_out_of_plan(third)

    await _plan(factory, author, Plan.PRO, NOW)
    async with factory() as session:
        standing = await _standing(session)
        assert await standing.limits_of(author) == LIMITS[Plan.FREE]
        assert await standing.strategy_out_of_plan(third)


async def test_the_admin_has_no_limit_whatever_the_case_of_the_setting(
    factory: Factory,
) -> None:
    admin, _ = await seeds.user(factory)
    await _set(
        factory, "UPDATE users SET email = :email WHERE id = :id", email=ADMIN_EMAIL, id=admin
    )
    *_, third = await _strategies(factory, admin, 3)

    async with factory() as session:
        standing = SqlAlchemyPlanStanding(session, LIMITS, ADMIN_EMAIL.upper(), _FixedClock())
        assert await standing.limits_of(admin) is None
        assert not await standing.strategy_out_of_plan(third)


async def test_an_empty_admin_setting_makes_nobody_unlimited(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    *_, third = await _strategies(factory, author, 3)

    async with factory() as session:
        standing = SqlAlchemyPlanStanding(session, LIMITS, "", _FixedClock())
        assert await standing.limits_of(author) == LIMITS[Plan.FREE]
        assert await standing.strategy_out_of_plan(third)


async def test_subscriptions_to_others_rank_by_creation_and_the_own_one_never_counts(
    factory: Factory,
) -> None:
    subscriber, pool = await seeds.user(factory)
    assert pool is not None
    author, _ = await seeds.user(factory)
    own_strategy = await seeds.strategy(factory, author_id=subscriber)
    own = await seeds.subscription(
        factory, subscriber, own_strategy, pool, created_at=NOW - timedelta(days=40)
    )
    others = await _strategies(factory, author, 4)
    leaving = await seeds.subscription(
        factory, subscriber, others[0], pool, status="LEAVING", created_at=NOW - timedelta(days=9)
    )
    first, second, third = [
        await seeds.subscription(
            factory, subscriber, strategy_id, pool, created_at=NOW - timedelta(days=8 - index)
        )
        for index, strategy_id in enumerate(others[1:])
    ]

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.active_subscriptions_to_others(subscriber) == 3
        assert [
            await standing.subscription_out_of_plan(s)
            for s in (own, leaving, first, second, third)
        ] == [False, False, False, False, True]


async def test_a_user_with_no_row_raises_rather_than_reading_as_unlimited(
    factory: Factory,
) -> None:
    async with factory() as session:
        standing = await _standing(session)
        with pytest.raises(LookupError):
            await standing.limits_of(UUID(int=0))
