"""Two subscriptions at the plan's limit cannot both pass (paid-plans S3, PP.3b), on real
PostgreSQL.

``Subscribe`` locks the user's row ``FOR UPDATE`` before it counts, so the second request
of one user waits for the first to commit and then counts its seat. Proven with a lock-hold
harness: the first request is paused after its count, holding the lock, and the second
must be seen still pending after a real wait. Without the lock the second counts one below
the limit, passes, and the user ends one over.

Lock order: ``Subscribe`` takes no pool lock, only the user row, before its own seat's
rows (as ``SuspendAccount`` orders them). An opening holds its pool lock and then the user
row ``FOR SHARE``; the last test holds that row as an opening does and proves the
subscription waits behind it and the opening never waits for the subscription.
"""

import asyncio
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.shared.domain.leverage import NEW_SEAT_LEVERAGE
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.strategies.domain.invite_code import InviteCode
from strategy_manager.strategies.domain.strategy import AllocationPercent
from strategy_manager.subscriptions.application.errors import PlanLimitReached
from strategy_manager.subscriptions.application.subscribe import Subscribe
from strategy_manager.subscriptions.infrastructure.adapters import (
    SqlAlchemyEnabledUserPools,
    SqlAlchemyInviteCodeSpend,
    SqlAlchemyStrategyLookup,
)
from strategy_manager.subscriptions.infrastructure.repository import (
    SqlAlchemySubscriptionRepository,
)
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.strategies.wiring import real_plan_door
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


class _NoCodes:
    """The strategies here are public: a code is never read."""

    async def check(self, user_id: UUID, strategy_id: UUID, typed: str) -> InviteCode | None:
        raise AssertionError("a public strategy never reads a code")


class _PausingDoor:
    """The real plan door, paused right after it has counted: the user row lock is then
    held, and so stays until the caller's transaction ends."""

    def __init__(self, inner: object, resume: asyncio.Event) -> None:
        self._inner = inner
        self._resume = resume

    async def lock_user(self, user_id: UUID) -> None:
        await self._inner.lock_user(user_id)  # type: ignore[attr-defined]

    async def subscriptions_at_limit(self, user_id: UUID) -> int | None:
        counted: int | None = await self._inner.subscriptions_at_limit(user_id)  # type: ignore[attr-defined]
        await self._resume.wait()
        return counted


async def _subscribe(
    session: AsyncSession, user_id: UUID, strategy_id: UUID, resume: asyncio.Event | None
) -> None:
    door = real_plan_door(session)
    use_case = Subscribe(
        subscriptions=SqlAlchemySubscriptionRepository(session),
        strategies=SqlAlchemyStrategyLookup(session),
        pools=SqlAlchemyEnabledUserPools(session),
        commit=session,
        clock=SystemClock(),
        codes=_NoCodes(),
        spend=SqlAlchemyInviteCodeSpend(session),
        plan_door=door if resume is None else _PausingDoor(door, resume),
    )
    await use_case.subscribe(
        user_id, strategy_id, AllocationPercent(Decimal("10")), NEW_SEAT_LEVERAGE
    )


async def _world(factory: Factory) -> tuple[UUID, UUID, UUID]:
    """A Free user with one seat in another author's strategy, and two more public
    strategies they could take: either alone fits under the limit of 2, both do not."""
    user, pool = await seeds.user(factory)
    assert pool is not None
    author, _ = await seeds.user(factory, pool=False)
    held = await seeds.strategy(factory, author_id=author)
    await seeds.subscription(factory, user, held, pool)
    first = await seeds.strategy(factory, author_id=author)
    second = await seeds.strategy(factory, author_id=author)
    return user, first, second


async def _seats(factory: Factory, user: UUID) -> int:
    async with factory() as session:
        return int(
            (
                await session.execute(
                    text("SELECT count(*) FROM subscriptions WHERE user_id = :u"), {"u": user}
                )
            ).scalar_one()
        )


async def test_two_subscriptions_at_the_limit_cannot_both_pass(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user, first, second = await _world(pg_session_factory)
    resume_a = asyncio.Event()

    async def subscribe_a() -> None:
        async with pg_session_factory() as session:
            await _subscribe(session, user, first, resume_a)

    async def subscribe_b() -> None:
        async with pg_session_factory() as session:
            await _subscribe(session, user, second, None)

    task_a = asyncio.create_task(subscribe_a())
    await asyncio.sleep(0.3)  # A has counted one below the limit and holds the user row
    task_b = asyncio.create_task(subscribe_b())
    await asyncio.sleep(0.5)
    assert not task_b.done(), "B counted without waiting for A's lock on the user row"

    resume_a.set()
    await task_a
    with pytest.raises(PlanLimitReached):
        await task_b

    assert await _seats(pg_session_factory, user) == 2


async def test_a_subscription_waits_for_an_opening_of_the_same_user_and_never_the_reverse(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user, first, _ = await _world(pg_session_factory)

    async with pg_session_factory() as opening:
        await opening.execute(text("SELECT id FROM users WHERE id = :id FOR SHARE"), {"id": user})
        async with pg_session_factory() as session:
            task = asyncio.create_task(_subscribe(session, user, first, None))
            await asyncio.sleep(0.5)
            assert not task.done(), "the subscription did not wait for the opening's row lock"
            # The opening goes on to read the seats the subscription would write next.
            await opening.execute(
                text("SELECT id FROM subscriptions WHERE user_id = :u FOR SHARE"), {"u": user}
            )
            await opening.commit()
            await task

    assert await _seats(pg_session_factory, user) == 2
