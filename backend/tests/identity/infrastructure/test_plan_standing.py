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

from strategy_manager.identity.domain.plan import GRACE, Plan, PlanLimits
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

    # The date has come: the grace keeps the plan in force for seven days.
    await _plan(factory, author, Plan.PRO, NOW)
    async with factory() as session:
        standing = await _standing(session)
        assert await standing.limits_of(author) == LIMITS[Plan.PRO]
        assert not await standing.strategy_out_of_plan(third)

    await _plan(factory, author, Plan.PRO, NOW - GRACE + timedelta(seconds=1))
    async with factory() as session:
        standing = await _standing(session)
        assert await standing.limits_of(author) == LIMITS[Plan.PRO]

    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    async with factory() as session:
        standing = await _standing(session)
        assert await standing.limits_of(author) == LIMITS[Plan.FREE]
        assert await standing.strategy_out_of_plan(third)


async def _choose(
    factory: Factory,
    user_id: UUID,
    *,
    plan_until: datetime,
    strategies: tuple[UUID, ...] = (),
    subscriptions: tuple[UUID, ...] = (),
    left_out: tuple[UUID, ...] = (),
    left_out_subscriptions: tuple[UUID, ...] = (),
) -> None:
    """A saved choice, written raw, made for ``plan_until``: what it keeps, and what was
    active when it was saved and it leaves out."""
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO plan_choices (user_id, plan_until, chosen_at) "
                "VALUES (:u, :until, :at)"
            ),
            {"u": user_id, "until": plan_until, "at": NOW},
        )
        for strategy_id in strategies:
            await session.execute(
                text(
                    "INSERT INTO plan_choice_items (id, user_id, strategy_id) "
                    "VALUES (gen_random_uuid(), :u, :s)"
                ),
                {"u": user_id, "s": strategy_id},
            )
        for subscription_id in subscriptions:
            await session.execute(
                text(
                    "INSERT INTO plan_choice_items (id, user_id, subscription_id) "
                    "VALUES (gen_random_uuid(), :u, :s)"
                ),
                {"u": user_id, "s": subscription_id},
            )
        for column, targets in (
            ("strategy_id", left_out),
            ("subscription_id", left_out_subscriptions),
        ):
            for target in targets:
                await session.execute(
                    text(
                        f"INSERT INTO plan_choice_items (id, user_id, {column}, kept) "
                        "VALUES (gen_random_uuid(), :u, :t, false)"
                    ),
                    {"u": user_id, "t": target},
                )
        await session.commit()


async def test_after_the_grace_what_the_choice_left_out_is_out_even_with_room(
    factory: Factory,
) -> None:
    # Owner decision D11: once the choice is saved, only what it keeps goes on opening; the
    # room it leaves stays unused.
    author, _ = await seeds.user(factory)
    first, second = await _strategies(factory, author, 2)
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(factory, author, plan_until=NOW - GRACE, strategies=(second,), left_out=(first,))

    async with factory() as session:
        standing = await _standing(session)
        assert [await standing.strategy_out_of_plan(s) for s in (first, second)] == [True, False]
        assert await standing.out_of_plan_strategies(author) == frozenset({first})
        assert await standing.strategies_out_of_plan([first, second]) == frozenset({first})


async def test_after_the_grace_an_empty_choice_keeps_nothing(factory: Factory) -> None:
    subscriber, pool = await seeds.user(factory)
    assert pool is not None
    author, _ = await seeds.user(factory)
    mine = await _strategies(factory, subscriber, 2)
    others = await _strategies(factory, author, 2)
    subs = [await seeds.subscription(factory, subscriber, each, pool) for each in others]
    await _plan(factory, subscriber, Plan.PRO, NOW - GRACE)
    await _choose(
        factory,
        subscriber,
        plan_until=NOW - GRACE,
        left_out=tuple(mine),
        left_out_subscriptions=tuple(subs),
    )

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.out_of_plan_strategies(subscriber) == frozenset(mine)
        assert await standing.out_of_plan_subscriptions(subscriber) == frozenset(subs)
        assert [await standing.subscription_out_of_plan(s) for s in subs] == [True, True]


async def test_during_the_grace_what_the_choice_left_out_still_opens(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    first, second = await _strategies(factory, author, 2)
    until = NOW - GRACE + timedelta(seconds=1)
    await _plan(factory, author, Plan.PRO, until)
    await _choose(factory, author, plan_until=until, strategies=(second,), left_out=(first,))

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.out_of_plan_strategies(author) == frozenset()
        assert not await standing.strategy_out_of_plan(first)


async def test_a_choice_for_another_date_leaves_nothing_out(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    first, second = await _strategies(factory, author, 2)
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(
        factory,
        author,
        plan_until=NOW - GRACE - timedelta(days=30),
        strategies=(second,),
        left_out=(first,),
    )

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.out_of_plan_strategies(author) == frozenset()


async def test_a_strategy_enabled_after_the_choice_takes_the_room_it_left(
    factory: Factory,
) -> None:
    # What was left out does not hold a place: a strategy enabled later ranks after the kept
    # one and within the limit.
    author, _ = await seeds.user(factory)
    first, second = await _strategies(factory, author, 2)
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(factory, author, plan_until=NOW - GRACE, strategies=(second,), left_out=(first,))
    newest = await seeds.strategy(factory, author_id=author)

    async with factory() as session:
        standing = await _standing(session)
        out = [await standing.strategy_out_of_plan(s) for s in (first, second, newest)]
        assert out == [True, False, False]
        assert await standing.out_of_plan_strategies(author) == frozenset({first})


async def test_a_saved_choice_ranks_the_chosen_strategies_first(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    first, second, third, fourth = await _strategies(factory, author, 4)
    # The grace is over just now, so the plan counts as Free (2 and 2); the choice was
    # made for this very date.
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(factory, author, plan_until=NOW - GRACE, strategies=(third, fourth))

    async with factory() as session:
        standing = await _standing(session)
        out = [await standing.strategy_out_of_plan(s) for s in (first, second, third, fourth)]
    assert out == [True, True, False, False]


async def test_a_choice_made_for_another_date_is_ignored(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    first, second, third, fourth = await _strategies(factory, author, 4)
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(
        factory, author, plan_until=NOW - GRACE - timedelta(days=30), strategies=(third, fourth)
    )

    async with factory() as session:
        standing = await _standing(session)
        out = [await standing.strategy_out_of_plan(s) for s in (first, second, third, fourth)]
    assert out == [False, False, True, True]


async def test_a_strategy_created_after_the_choice_ranks_after_the_chosen(
    factory: Factory,
) -> None:
    author, _ = await seeds.user(factory)
    first, second, third = await _strategies(factory, author, 3)
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(factory, author, plan_until=NOW - GRACE, strategies=(second, third))
    newest = await seeds.strategy(factory, author_id=author)

    async with factory() as session:
        standing = await _standing(session)
        out = [await standing.strategy_out_of_plan(s) for s in (first, second, third, newest)]
    # Chosen first (second, third), then by age among the rest (first, newest).
    assert out == [True, False, False, True]


async def test_a_saved_choice_ranks_the_chosen_subscriptions_first(factory: Factory) -> None:
    subscriber, pool = await seeds.user(factory)
    assert pool is not None
    author, _ = await seeds.user(factory)
    others = await _strategies(factory, author, 3)
    subs = [
        await seeds.subscription(
            factory, subscriber, strategy_id, pool, created_at=NOW - timedelta(days=8 - index)
        )
        for index, strategy_id in enumerate(others)
    ]
    await _plan(factory, subscriber, Plan.PRO, NOW - GRACE)
    await _choose(factory, subscriber, plan_until=NOW - GRACE, subscriptions=(subs[2], subs[1]))

    async with factory() as session:
        standing = await _standing(session)
        assert [await standing.subscription_out_of_plan(s) for s in subs] == [True, False, False]


async def test_the_strategies_out_of_plan_are_listed_whole_as_the_row_rule_says(
    factory: Factory,
) -> None:
    author, _ = await seeds.user(factory)
    first, second, third, fourth = await _strategies(factory, author, 4)
    await _set(factory, "UPDATE strategies SET enabled = false WHERE id = :id", id=first)
    await _plan(factory, author, Plan.PRO, NOW - GRACE)
    await _choose(factory, author, plan_until=NOW - GRACE, strategies=(fourth, third))

    async with factory() as session:
        standing = await _standing(session)
        listed = await standing.out_of_plan_strategies(author)
        singly = {
            s for s in (first, second, third, fourth) if await standing.strategy_out_of_plan(s)
        }
    # Free's two: the chosen fourth and third stay; the second is out; the disabled first
    # is not active, so not this rule's.
    assert listed == {second} == singly


async def test_the_subscriptions_out_of_plan_are_listed_whole_as_the_row_rule_says(
    factory: Factory,
) -> None:
    subscriber, pool = await seeds.user(factory)
    assert pool is not None
    author, _ = await seeds.user(factory)
    others = await _strategies(factory, author, 3)
    subs = [
        await seeds.subscription(
            factory, subscriber, strategy_id, pool, created_at=NOW - timedelta(days=8 - index)
        )
        for index, strategy_id in enumerate(others)
    ]

    async with factory() as session:
        standing = await _standing(session)
        assert await standing.out_of_plan_subscriptions(subscriber) == {subs[2]}


async def test_strategies_of_several_authors_are_judged_by_their_own_plans(
    factory: Factory,
) -> None:
    free_author, _ = await seeds.user(factory)
    paid_author, _ = await seeds.user(factory)
    free = await _strategies(factory, free_author, 3)
    paid = await _strategies(factory, paid_author, 3)
    await _plan(factory, paid_author, Plan.PRO, NOW + timedelta(days=5))
    await _set(factory, "UPDATE strategies SET enabled = false WHERE id = :id", id=free[0])

    async with factory() as session:
        standing = await _standing(session)
        out = await standing.strategies_out_of_plan([*free, *paid])
        none = await standing.strategies_out_of_plan([])

    # The free author's disabled first is not active, so their second and third stay.
    assert out == frozenset()
    assert none == frozenset()
    await _set(factory, "UPDATE strategies SET enabled = true WHERE id = :id", id=free[0])
    async with factory() as session:
        standing = await _standing(session)
        assert await standing.strategies_out_of_plan([*free, *paid]) == {free[2]}


async def test_the_admin_has_nothing_out_of_plan_in_the_lists(factory: Factory) -> None:
    admin, _ = await seeds.user(factory)
    email = f"lists-{admin}@example.com"
    await _set(factory, "UPDATE users SET email = :email WHERE id = :id", email=email, id=admin)
    await _strategies(factory, admin, 3)

    async with factory() as session:
        standing = SqlAlchemyPlanStanding(session, LIMITS, email, _FixedClock())
        assert await standing.out_of_plan_strategies(admin) == frozenset()
        assert await standing.out_of_plan_subscriptions(admin) == frozenset()


async def test_without_a_choice_the_ranking_is_the_oldest_first(factory: Factory) -> None:
    author, _ = await seeds.user(factory)
    first, second, third = await _strategies(factory, author, 3)
    # A choice of another user changes nothing of this one's ranking.
    other, _ = await seeds.user(factory)
    await _choose(factory, other, plan_until=NOW, strategies=(first,))

    async with factory() as session:
        standing = await _standing(session)
        out = [await standing.strategy_out_of_plan(s) for s in (first, second, third)]
    assert out == [False, False, True]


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
