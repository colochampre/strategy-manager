"""Two enables at the plan's limit cannot both pass (paid-plans S3, PP.3b), on real PostgreSQL.

``UpdateStrategy`` locks the author's user row ``FOR UPDATE`` before it counts, so the
second enable waits for the first to commit and then counts it. Proven the way
``test_update_strategy_concurrency.py`` proves the strategy row lock: the first request
is paused after its count, holding the lock, and the second must be seen still pending
after a real wait. Without the lock the second counts one below the limit, passes, and
the author ends one over.

Lock order: the user row is taken before any strategy row, as ``SuspendAccount`` takes
them, and after the pool locks, as an opening does (pool lock, then the user row ``FOR
SHARE``). The last test holds an opening's two locks and proves an enable waits behind
them without the opening ever waiting for the enable.
"""

import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.strategies.application.update_strategy import (
    PlanLimitReached,
    UpdateCommand,
    UpdateStrategy,
)
from strategy_manager.strategies.infrastructure.enablement_log import SqlAlchemyEnablementLog
from strategy_manager.strategies.infrastructure.repository import SqlAlchemyStrategyRepository
from tests.strategies.author_names import FixedAuthorNames
from tests.strategies.wiring import real_disable_guard
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


class _PausingDoor:
    """The real plan door, paused right after it has counted: the user row lock is
    then held, and so stays until the caller's transaction ends."""

    def __init__(self, inner: object, resume: asyncio.Event) -> None:
        self._inner = inner
        self._resume = resume

    async def lock_user(self, user_id: UUID) -> None:
        await self._inner.lock_user(user_id)  # type: ignore[attr-defined]

    async def strategies_at_limit(self, user_id: UUID) -> int | None:
        counted: int | None = await self._inner.strategies_at_limit(user_id)  # type: ignore[attr-defined]
        await self._resume.wait()
        return counted


async def _enable(session: AsyncSession, strategy_id: UUID, resume: asyncio.Event | None) -> None:
    guard = real_disable_guard(session)
    if resume is not None:
        guard["plan_door"] = _PausingDoor(guard["plan_door"], resume)  # type: ignore[typeddict-item]
    use_case = UpdateStrategy(
        repository=SqlAlchemyStrategyRepository(session),
        commit=session,
        enablement_log=SqlAlchemyEnablementLog(session),
        clock=SystemClock(),
        author_names=FixedAuthorNames(),
        **guard,
    )
    await use_case.update(UpdateCommand(strategy_id=strategy_id, enabled=True))


async def _author_with_room_for_one(factory: Factory) -> tuple[UUID, UUID, UUID]:
    """A Free author with one enabled strategy and two disabled ones: either disabled
    one alone fits under the limit of 2, both together do not."""
    author, _ = await seeds.user(factory)
    await seeds.strategy(factory, author_id=author)
    first = await seeds.strategy(factory, author_id=author)
    second = await seeds.strategy(factory, author_id=author)
    async with factory() as session:
        await session.execute(
            text("UPDATE strategies SET enabled = false WHERE id IN (:a, :b)"),
            {"a": first, "b": second},
        )
        await session.commit()
    return author, first, second


async def _enabled(factory: Factory, author: UUID) -> int:
    async with factory() as session:
        return int(
            (
                await session.execute(
                    text("SELECT count(*) FROM strategies WHERE author_id = :a AND enabled"),
                    {"a": author},
                )
            ).scalar_one()
        )


async def test_two_enables_at_the_limit_cannot_both_pass(
    pg_session_factory: Factory,
) -> None:
    author, first, second = await _author_with_room_for_one(pg_session_factory)
    resume_a = asyncio.Event()

    async def enable_a() -> None:
        async with pg_session_factory() as session:
            await _enable(session, first, resume_a)

    async def enable_b() -> None:
        async with pg_session_factory() as session:
            await _enable(session, second, None)

    task_a = asyncio.create_task(enable_a())
    await asyncio.sleep(0.3)  # A has counted one below the limit and holds the user row
    task_b = asyncio.create_task(enable_b())
    await asyncio.sleep(0.5)
    assert not task_b.done(), "B counted without waiting for A's lock on the user row"

    resume_a.set()
    await task_a
    with pytest.raises(PlanLimitReached):
        await task_b

    assert await _enabled(pg_session_factory, author) == 2


async def test_an_enable_waits_for_an_opening_of_the_same_user_and_never_the_reverse(
    pg_session_factory: Factory,
) -> None:
    """An opening holds the user's row ``FOR SHARE`` until its reservation commits. The
    enable's ``FOR UPDATE`` waits for it; the opening, which asks for nothing of the
    strategy row the enable takes after, never waits for the enable."""
    author, first, _ = await _author_with_room_for_one(pg_session_factory)

    async with pg_session_factory() as opening:
        await opening.execute(
            text("SELECT id FROM users WHERE id = :id FOR SHARE"), {"id": author}
        )
        async with pg_session_factory() as session:
            task = asyncio.create_task(_enable(session, first, None))
            await asyncio.sleep(0.5)
            assert not task.done(), "the enable did not wait for the opening's row lock"
            # The opening goes on to read the strategy the enable would lock next.
            await opening.execute(
                text("SELECT enabled FROM strategies WHERE id = :id FOR SHARE"), {"id": first}
            )
            await opening.commit()
            await task

    assert await _enabled(pg_session_factory, author) == 2
