"""``out_of_plan`` on the author's own strategies (paid-plans PP.4, D9), on real PostgreSQL.

``GET /api/strategies`` (My strategies) and the single-strategy reads say whether each
strategy is out of plan: active and ranked past its author's limit, as the signal path
refuses it. The admin has no limit, a disabled or archived strategy is not active, and a
saved choice ranks the chosen first.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.identity.domain.plan import GRACE
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import get_settings
from tests.identity_auth import (
    ADMIN_HEADERS,
    OTHER_HEADERS,
    act_as,
    seed_admin,
    sign_in_as_admin,
)
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)
    monkeypatch.setattr(get_settings(), "dry_run", False)


def _client(factory: Factory, user_id: UUID, headers: dict[str, str]) -> AsyncClient:
    app = create_app()
    act_as(app, user_id)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=headers)


async def _author(factory: Factory, count: int) -> tuple[UUID, list[UUID]]:
    """A user with ``count`` enabled strategies, a minute apart, oldest first."""
    author, _ = await seeds.user(factory)
    ids = []
    for index in range(count):
        strategy_id = await seeds.strategy(factory, author_id=author)
        async with factory() as session:
            await session.execute(
                text("UPDATE strategies SET created_at = :at WHERE id = :id"),
                {"at": NOW - timedelta(days=30) + timedelta(minutes=index), "id": strategy_id},
            )
            await session.commit()
        ids.append(strategy_id)
    return author, ids


async def _flags(client: AsyncClient) -> dict[str, bool]:
    response = await client.get("/api/strategies", params={"include_archived": True})
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()
    return {row["id"]: row["out_of_plan"] for row in rows}


async def test_the_third_strategy_of_a_free_author_is_out_of_plan(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    author, (first, second, third) = await _author(pg_session_factory, 3)

    async with _client(pg_session_factory, author, OTHER_HEADERS) as client:
        flags = await _flags(client)

    assert flags == {str(first): False, str(second): False, str(third): True}


async def test_a_plan_in_force_keeps_them_all_and_the_end_of_the_grace_drops_the_third(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    author, (first, second, third) = await _author(pg_session_factory, 3)
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id"),
            {"until": NOW - timedelta(days=1), "id": author},
        )
        await session.commit()
    async with _client(pg_session_factory, author, OTHER_HEADERS) as client:
        in_grace = await _flags(client)
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE users SET plan_until = :until WHERE id = :id"),
            {"until": NOW - GRACE - timedelta(minutes=1), "id": author},
        )
        await session.commit()
    async with _client(pg_session_factory, author, OTHER_HEADERS) as client:
        lapsed = await _flags(client)

    assert set(in_grace.values()) == {False}
    assert lapsed == {str(first): False, str(second): False, str(third): True}


async def test_a_disabled_or_archived_strategy_is_never_out_of_plan(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    author, (first, second, third) = await _author(pg_session_factory, 3)
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE strategies SET enabled = false WHERE id = :id"), {"id": third}
        )
        await session.commit()

    async with _client(pg_session_factory, author, OTHER_HEADERS) as client:
        flags = await _flags(client)

    assert set(flags.values()) == {False}


async def test_a_saved_choice_ranks_the_chosen_first(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    author, (first, second, third) = await _author(pg_session_factory, 3)
    until = NOW - GRACE - timedelta(minutes=1)
    async with pg_session_factory() as session:
        await session.execute(
            text("UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id"),
            {"until": until, "id": author},
        )
        await session.execute(
            text("INSERT INTO plan_choices (user_id, plan_until, chosen_at) VALUES (:u, :t, :t)"),
            {"u": author, "t": until},
        )
        for chosen in (third, second):
            await session.execute(
                text(
                    "INSERT INTO plan_choice_items (id, user_id, strategy_id) "
                    "VALUES (gen_random_uuid(), :u, :s)"
                ),
                {"u": author, "s": chosen},
            )
        await session.commit()

    async with _client(pg_session_factory, author, OTHER_HEADERS) as client:
        flags = await _flags(client)

    assert flags == {str(first): True, str(second): False, str(third): False}


async def test_the_single_reads_say_it_too(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    author, (first, _, third) = await _author(pg_session_factory, 3)

    async with _client(pg_session_factory, author, OTHER_HEADERS) as client:
        kept = await client.get(f"/api/strategies/{first}")
        out = await client.get(f"/api/strategies/{third}")

    assert (kept.json()["out_of_plan"], out.json()["out_of_plan"]) == (False, True)


async def test_the_admin_has_no_limit(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    async with pg_session_factory() as session:
        admin = await seed_admin(session)
        await session.commit()
    ids = [await seeds.strategy(pg_session_factory, author_id=admin) for _ in range(3)]

    async with _client(pg_session_factory, admin, ADMIN_HEADERS) as client:
        flags = await _flags(client)

    assert flags == {str(each): False for each in ids}
