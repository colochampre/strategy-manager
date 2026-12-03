"""Subscribing past the plan's limit is refused at the door (paid-plans S3, S4, PP.3b).

``POST /api/subscriptions`` answers 409 ``PLAN_LIMIT_REACHED`` when the user already has as
many ACTIVE subscriptions to strategies OTHER users author as their plan allows (Free: 2),
by the public listing, a link or a code alike, and writes nothing: no seat, no spent code.
The author's own subscription to their own strategy never counts and is never refused.
The admin has no limit; a paid plan counts only while its ``plan_until`` is in the future.
"""

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from tests.identity_auth import (
    ADMIN_HEADERS,
    OTHER_EMAIL,
    OTHER_HEADERS,
    seed_admin,
    sign_in_as_admin,
    waive_profile_gate,
)
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import seed_pool
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
CODE = "K7QM-2XRA"
TOKEN = "t" * 43


@dataclass(frozen=True)
class World:
    api: AsyncClient
    factory: Factory
    admin: UUID
    admin_pool: int
    reader: UUID
    reader_pool: int


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)
    waive_profile_gate(monkeypatch)


@pytest.fixture
async def world(pg_session_factory: Factory) -> AsyncIterator[World]:  # noqa: F811
    """The admin and the other user, each with a pool on the strategies' market; every
    test starts both on Free."""
    async with pg_session_factory() as session:
        admin = await seed_admin(session)
        await session.execute(
            text(
                "INSERT INTO users (id, email) VALUES (:id, :email) ON CONFLICT (email) DO NOTHING"
            ),
            {"id": uuid4(), "email": OTHER_EMAIL},
        )
        reader = UUID(
            str(
                (
                    await session.execute(
                        text("SELECT id FROM users WHERE email = :e"), {"e": OTHER_EMAIL}
                    )
                ).scalar_one()
            )
        )
        await session.execute(text("UPDATE users SET plan = 'FREE', plan_until = NULL"))
        pools = {}
        for user_id in (admin, reader):
            pools[user_id] = await seed_pool(session, seeds.MARKET, user_id=user_id)
        await session.commit()

    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as api:
        yield World(api, pg_session_factory, admin, pools[admin], reader, pools[reader])
    async with pg_session_factory() as session:
        await session.execute(text("UPDATE users SET plan = 'FREE', plan_until = NULL"))
        await session.commit()


async def _sql(world: World, sql: str, **params: Any) -> None:
    async with world.factory() as session:
        await session.execute(text(sql), params)
        await session.commit()


async def _holding(world: World, user: UUID, pool: int, count: int) -> None:
    """``user`` holds ``count`` ACTIVE seats on public strategies of other authors."""
    for _ in range(count):
        author, _ = await seeds.user(world.factory, pool=False)
        strategy_id = await seeds.strategy(world.factory, author_id=author)
        await seeds.subscription(world.factory, user, strategy_id, pool)


async def _offered(world: World) -> UUID:
    """A public strategy of a fresh author the user holds no seat in."""
    author, _ = await seeds.user(world.factory, pool=False)
    return await seeds.strategy(world.factory, author_id=author)


async def _subscribe(
    world: World, strategy_id: UUID, headers: dict[str, str] = OTHER_HEADERS, **entry: str
) -> Response:
    body = {"strategy_id": str(strategy_id), "allocation_percent": "10", **entry}
    return await world.api.post("/api/subscriptions", json=body, headers=headers)


def _refused(response: Response) -> None:
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "PLAN_LIMIT_REACHED"
    assert detail["message"]


async def test_subscribing_at_the_plan_limit_is_refused_and_writes_nothing(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 2)
    target = await _offered(world)
    before = await seeds.rows(world.factory)

    _refused(await _subscribe(world, target))

    assert await seeds.rows(world.factory) == before


async def test_subscribing_below_the_plan_limit_is_allowed(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 1)
    target = await _offered(world)

    response = await _subscribe(world, target)

    assert response.status_code == 201, response.text


async def test_a_link_cannot_get_past_the_limit(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 2)
    author, _ = await seeds.user(world.factory, pool=False)
    target = await seeds.strategy(world.factory, author_id=author)
    await _sql(
        world,
        "UPDATE strategies SET visibility = 'LINK', share_token = :t WHERE id = :id",
        t=TOKEN,
        id=target,
    )
    before = await seeds.rows(world.factory)

    _refused(await _subscribe(world, target, link_token=TOKEN))

    assert await seeds.rows(world.factory) == before


async def test_a_code_cannot_get_past_the_limit_and_is_not_spent(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 2)
    author, _ = await seeds.user(world.factory, pool=False)
    target = await seeds.strategy(world.factory, author_id=author, visibility="PRIVATE")
    code_id = uuid4()
    now = datetime.now(UTC)
    await _sql(
        world,
        "INSERT INTO invite_codes (id, strategy_id, code_hash, hint, created_at, expires_at) "
        "VALUES (:id, :s, :h, :hint, :c, :e)",
        id=code_id,
        s=target,
        h=hashlib.sha256(CODE.replace("-", "").encode()).hexdigest(),
        hint=CODE[-4:],
        c=now,
        e=now + timedelta(days=7),
    )
    before = await seeds.rows(world.factory)

    _refused(await _subscribe(world, target, invite_code=CODE))

    assert await seeds.rows(world.factory) == before
    async with world.factory() as session:
        spent = (
            await session.execute(
                text("SELECT redeemed_by FROM invite_codes WHERE id = :id"), {"id": code_id}
            )
        ).scalar_one()
    assert spent is None


async def test_the_admin_has_no_limit(world: World) -> None:
    await _holding(world, world.admin, world.admin_pool, 3)
    target = await _offered(world)

    response = await _subscribe(world, target, ADMIN_HEADERS)

    assert response.status_code == 201, response.text


async def test_a_paid_plan_in_force_allows_what_free_refuses(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 2)
    target = await _offered(world)
    await _sql(
        world,
        "UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id",
        until=datetime.now(UTC) + timedelta(days=30),
        id=world.reader,
    )

    response = await _subscribe(world, target)

    assert response.status_code == 201, response.text


async def test_an_expired_paid_plan_counts_as_free(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 2)
    target = await _offered(world)
    await _sql(
        world,
        "UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id",
        # Past the grace (seven days) too: inside it the plan is still in force.
        until=datetime.now(UTC) - timedelta(days=8),
        id=world.reader,
    )

    _refused(await _subscribe(world, target))


async def test_ones_own_seat_in_ones_own_strategy_is_never_counted(world: World) -> None:
    own = await seeds.strategy(world.factory, author_id=world.reader)
    await seeds.subscription(world.factory, world.reader, own, world.reader_pool)
    await _holding(world, world.reader, world.reader_pool, 1)
    target = await _offered(world)

    response = await _subscribe(world, target)

    assert response.status_code == 201, response.text


async def test_subscribing_to_ones_own_strategy_is_never_refused(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 2)
    own = await seeds.strategy(world.factory, author_id=world.reader)

    response = await _subscribe(world, own)

    assert response.status_code == 201, response.text


async def test_a_seat_that_has_ended_or_is_leaving_does_not_count(world: World) -> None:
    await _holding(world, world.reader, world.reader_pool, 1)
    author, _ = await seeds.user(world.factory, pool=False)
    gone = await seeds.strategy(world.factory, author_id=author)
    await seeds.subscription(world.factory, world.reader, gone, world.reader_pool, status="ENDED")
    leaving = await seeds.strategy(world.factory, author_id=author)
    await seeds.subscription(
        world.factory, world.reader, leaving, world.reader_pool, status="LEAVING"
    )
    target = await _offered(world)

    response = await _subscribe(world, target)

    assert response.status_code == 201, response.text
