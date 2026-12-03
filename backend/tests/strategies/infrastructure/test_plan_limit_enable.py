"""Enabling a strategy past the plan's limit is refused at the door (paid-plans S3, S4, PP.3b).

``PATCH /api/strategies/{id}`` that turns ``enabled`` from false to true answers 409
``PLAN_LIMIT_REACHED`` when the author already has as many active (enabled, not archived)
strategies as their plan allows, and writes nothing. Disabling, and an update that does not
change ``enabled``, are never refused. The admin has no limit; a paid plan counts only
while its ``plan_until`` is in the future. The plan's limits are settings (Free: 2).
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.shared import db as shared_db
from strategy_manager.strategies.infrastructure.router import router as strategies_router
from tests.identity_auth import (
    ADMIN_HEADERS,
    OTHER_EMAIL,
    OTHER_HEADERS,
    seed_admin,
    sign_in_as_admin,
    waive_profile_gate,
)
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class World:
    client: AsyncClient
    factory: Factory
    admin_id: UUID
    other_id: UUID


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)
    waive_profile_gate(monkeypatch)


@pytest.fixture
async def world(pg_session_factory: Factory) -> AsyncIterator[World]:
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE strategy_enablement_events"))
        admin_id = await seed_admin(session)
        await session.execute(
            text(
                "INSERT INTO users (id, email) VALUES (:id, :email) ON CONFLICT (email) DO NOTHING"
            ),
            {"id": uuid4(), "email": OTHER_EMAIL},
        )
        other_id = UUID(
            str(
                (
                    await session.execute(
                        text("SELECT id FROM users WHERE email = :email"), {"email": OTHER_EMAIL}
                    )
                ).scalar_one()
            )
        )
        # ``users`` outlives the truncates: every test starts on Free.
        await session.execute(text("UPDATE users SET plan = 'FREE', plan_until = NULL"))
        await session.commit()

    app = FastAPI()
    app.include_router(strategies_router)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as api:
        yield World(api, pg_session_factory, admin_id, other_id)


async def _strategies(
    world: World, author_id: UUID, *, enabled: int, disabled: int = 0
) -> list[UUID]:
    """``enabled`` enabled strategies of the author, then ``disabled`` disabled ones."""
    ids = [await seeds.strategy(world.factory, author_id=author_id) for _ in range(enabled)]
    for _ in range(disabled):
        strategy_id = await seeds.strategy(world.factory, author_id=author_id)
        await _sql(world, "UPDATE strategies SET enabled = false WHERE id = :id", id=strategy_id)
        ids.append(strategy_id)
    return ids


async def _sql(world: World, sql: str, **params: Any) -> None:
    async with world.factory() as session:
        await session.execute(text(sql), params)
        await session.commit()


async def _row(world: World, strategy_id: UUID) -> tuple[Any, ...]:
    async with world.factory() as session:
        return tuple(
            (
                await session.execute(
                    text("SELECT * FROM strategies WHERE id = :id"), {"id": strategy_id}
                )
            ).one()
        )


async def _events(world: World) -> int:
    async with world.factory() as session:
        count = await session.execute(text("SELECT count(*) FROM strategy_enablement_events"))
        return int(count.scalar_one())


async def _enable(world: World, strategy_id: UUID, headers: dict[str, str] = OTHER_HEADERS) -> Any:
    return await world.client.patch(
        f"/strategies/{strategy_id}", json={"enabled": True}, headers=headers
    )


async def test_enabling_a_strategy_at_the_plan_limit_is_refused_and_writes_nothing(
    world: World,
) -> None:
    *_, third = await _strategies(world, world.other_id, enabled=2, disabled=1)
    before = await _row(world, third)
    events = await _events(world)

    response = await _enable(world, third)

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error"] == "PLAN_LIMIT_REACHED"
    assert detail["message"]
    assert await _row(world, third) == before
    assert await _events(world) == events


async def test_enabling_below_the_plan_limit_is_allowed(world: World) -> None:
    *_, second = await _strategies(world, world.other_id, enabled=1, disabled=1)

    response = await _enable(world, second)

    assert response.status_code == 200, response.text
    assert response.json()["enabled"] is True
    assert await _events(world) == 1


async def test_an_archived_strategy_does_not_count_against_the_limit(world: World) -> None:
    first, second, third = await _strategies(world, world.other_id, enabled=2, disabled=1)
    await _sql(
        world, "UPDATE strategies SET archived_at = now() WHERE id = :id", id=second
    )

    response = await _enable(world, third)

    assert response.status_code == 200, response.text
    assert first


async def test_the_admin_has_no_limit(world: World) -> None:
    *_, fourth = await _strategies(world, world.admin_id, enabled=3, disabled=1)

    response = await _enable(world, fourth, ADMIN_HEADERS)

    assert response.status_code == 200, response.text


async def test_a_paid_plan_in_force_allows_what_free_refuses(world: World) -> None:
    *_, third = await _strategies(world, world.other_id, enabled=2, disabled=1)
    await _sql(
        world,
        "UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id",
        until=datetime.now(UTC) + timedelta(days=30),
        id=world.other_id,
    )

    response = await _enable(world, third)

    assert response.status_code == 200, response.text


async def test_an_expired_paid_plan_counts_as_free(world: World) -> None:
    *_, third = await _strategies(world, world.other_id, enabled=2, disabled=1)
    await _sql(
        world,
        "UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id",
        # Past the grace (seven days) too: inside it the plan is still in force.
        until=datetime.now(UTC) - timedelta(days=8),
        id=world.other_id,
    )

    response = await _enable(world, third)

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "PLAN_LIMIT_REACHED"


async def test_another_authors_strategies_do_not_count(world: World) -> None:
    await _strategies(world, world.admin_id, enabled=3)
    *_, mine = await _strategies(world, world.other_id, enabled=0, disabled=1)

    response = await _enable(world, mine)

    assert response.status_code == 200, response.text


async def test_disabling_is_never_refused_even_over_the_limit(world: World) -> None:
    first, *_ = await _strategies(world, world.other_id, enabled=3)

    response = await world.client.patch(
        f"/strategies/{first}", json={"enabled": False}, headers=OTHER_HEADERS
    )

    assert response.status_code == 200, response.text
    assert response.json()["enabled"] is False


async def test_an_update_that_leaves_enabled_alone_is_never_refused(world: World) -> None:
    first, *_ = await _strategies(world, world.other_id, enabled=3)

    renamed = await world.client.patch(
        f"/strategies/{first}", json={"name": "renamed"}, headers=OTHER_HEADERS
    )
    already_enabled = await _enable(world, first)

    assert renamed.status_code == 200, renamed.text
    assert already_enabled.status_code == 200, already_enabled.text
