"""``PUT /api/admin/users/{user_id}/plan`` (paid-plans PP.3a, D6), on real PostgreSQL.

Until payment exists the admin assigns a plan by hand, always with an end date still
to come, or moves a user back to Free, which has none. Every assignment is recorded:
to whom, which plan, until when, by whom and when. ``GET /api/admin/users`` names each
user's plan and its date. A refused assignment writes nothing.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.identity.domain.plan import GRACE
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from tests.identity_auth import ADMIN_HEADERS, OTHER_HEADERS, seed_admin, sign_in_as_admin
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

USERS = "/api/admin/users"


def _plan(user_id: UUID | str) -> str:
    return f"{USERS}/{user_id}/plan"


def _ahead(days: int = 30) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).replace(microsecond=0).isoformat()


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)


@pytest.fixture
async def admin(
    pg_session_factory: Factory,  # noqa: F811
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=ADMIN_HEADERS
    ) as client:
        yield client


async def _user(factory: Factory) -> tuple[UUID, str]:
    email = f"user-{uuid4().hex}@example.com"
    async with factory() as session:
        user_id = await seed_user(session, email)
        await session.commit()
    return user_id, email


async def _stored(factory: Factory, user_id: UUID) -> tuple[Any, ...]:
    async with factory() as session:
        row = (
            await session.execute(
                text("SELECT plan, plan_until FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one()
    return tuple(row)


async def _records(factory: Factory, user_id: UUID) -> list[tuple[Any, ...]]:
    async with factory() as session:
        rows = await session.execute(
            text(
                "SELECT plan, plan_until, assigned_by, assigned_at IS NOT NULL "
                "FROM plan_assignments WHERE user_id = :id ORDER BY assigned_at"
            ),
            {"id": user_id},
        )
    return [tuple(row) for row in rows]


async def _listed(admin: AsyncClient, email: str) -> dict[str, Any]:
    response = await admin.get(USERS)
    assert response.status_code == 200, response.text
    found = [each for each in response.json() if each["email"] == email]
    assert len(found) == 1, f"{email} is listed {len(found)} times"
    entry: dict[str, Any] = found[0]
    return entry


async def _admin_id(factory: Factory) -> UUID:
    async with factory() as session:
        admin_id = await seed_admin(session)
        await session.commit()
    return admin_id


async def test_a_new_user_is_listed_on_free_with_no_date(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    _, email = await _user(pg_session_factory)

    entry = await _listed(admin, email)

    assert entry.get("plan") == "FREE"
    assert entry.get("plan_until", "no plan_until field") is None


async def _set_plan(factory: Factory, user_id: UUID, plan: str, until: datetime | None) -> None:
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id"),
            {"plan": plan, "until": until, "id": user_id},
        )
        await session.commit()


async def test_the_list_names_the_plan_in_force_and_the_end_of_the_grace(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    now = datetime.now(UTC)
    cases = {
        "running": ("PRO", now + timedelta(days=3), "PRO", False),
        "in_grace": ("PREMIUM", now - timedelta(days=1), "PREMIUM", True),
        "last_minute": ("PRO", now - GRACE + timedelta(minutes=5), "PRO", True),
        "over": ("PRO", now - GRACE - timedelta(minutes=5), "FREE", False),
        "free": ("FREE", None, "FREE", False),
    }
    emails: dict[str, str] = {}
    for name, (plan, until, _, _) in cases.items():
        user_id, emails[name] = await _user(pg_session_factory)
        await _set_plan(pg_session_factory, user_id, plan, until)

    for name, (plan, until, in_force, in_grace) in cases.items():
        entry = await _listed(admin, emails[name])
        assert entry.get("plan_in_force") == in_force, name
        assert entry["plan"] == plan, name
        grace = entry.get("grace_until", "no grace_until field")
        if in_grace:
            assert until is not None
            assert datetime.fromisoformat(grace) == until + GRACE, name
        else:
            assert grace is None, name


async def test_the_admin_assigns_a_plan_and_it_is_stored_recorded_and_listed(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    admin_id = await _admin_id(pg_session_factory)
    user_id, email = await _user(pg_session_factory)
    until = _ahead(30)

    response = await admin.put(_plan(user_id), json={"plan": "PRO", "until": until})

    assert response.status_code == 204, response.text
    expected_until = datetime.fromisoformat(until)
    assert await _stored(pg_session_factory, user_id) == ("PRO", expected_until)
    assert await _records(pg_session_factory, user_id) == [
        ("PRO", expected_until, admin_id, True)
    ]
    entry = await _listed(admin, email)
    assert entry.get("plan") == "PRO"
    assert datetime.fromisoformat(entry["plan_until"]) == expected_until


async def test_moving_back_to_free_clears_the_date_and_is_recorded_too(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    admin_id = await _admin_id(pg_session_factory)
    user_id, _ = await _user(pg_session_factory)
    await admin.put(_plan(user_id), json={"plan": "PREMIUM", "until": _ahead(365)})

    response = await admin.put(_plan(user_id), json={"plan": "FREE", "until": None})

    assert response.status_code == 204, response.text
    assert await _stored(pg_session_factory, user_id) == ("FREE", None)
    records = await _records(pg_session_factory, user_id)
    assert [record[0] for record in records] == ["PREMIUM", "FREE"]
    assert records[1] == ("FREE", None, admin_id, True)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"plan": "PRO", "until": None}, "PLAN_NEEDS_AN_END_DATE"),
        ({"plan": "PRO", "until": "2020-01-01T00:00:00+00:00"}, "PLAN_END_DATE_PASSED"),
        ({"plan": "FREE", "until": "2099-01-01T00:00:00+00:00"}, "FREE_HAS_NO_END_DATE"),
    ],
)
async def test_an_assignment_breaking_the_rules_is_refused_and_writes_nothing(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
    body: dict[str, Any],
    error: str,
) -> None:
    user_id, _ = await _user(pg_session_factory)

    response = await admin.put(_plan(user_id), json=body)

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {"error": error}
    assert await _stored(pg_session_factory, user_id) == ("FREE", None)
    assert await _records(pg_session_factory, user_id) == []


async def test_an_unknown_account_is_a_404(admin: AsyncClient) -> None:
    response = await admin.put(_plan(uuid4()), json={"plan": "PRO", "until": _ahead()})

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == {"error": "USER_NOT_FOUND"}


async def test_a_deleted_account_is_a_404_and_nothing_is_recorded(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    user_id, _ = await _user(pg_session_factory)
    async with pg_session_factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "display_name = NULL, deleted_at = now() WHERE id = :id"
            ),
            {"id": user_id},
        )
        await session.commit()

    response = await admin.put(_plan(user_id), json={"plan": "PRO", "until": _ahead()})

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == {"error": "USER_NOT_FOUND"}
    assert await _stored(pg_session_factory, user_id) == ("FREE", None)
    assert await _records(pg_session_factory, user_id) == []


async def test_another_user_is_refused_and_nothing_changes(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    user_id, _ = await _user(pg_session_factory)

    response = await admin.put(
        _plan(user_id), json={"plan": "PRO", "until": _ahead()}, headers=OTHER_HEADERS
    )

    assert response.status_code == 403, response.text
    assert await _stored(pg_session_factory, user_id) == ("FREE", None)
    assert await _records(pg_session_factory, user_id) == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"plan": "GOLD", "until": "2099-01-01T00:00:00+00:00"},
        {"plan": "pro", "until": "2099-01-01T00:00:00+00:00"},
        {"plan": "PRO", "until": "2099-01-01T00:00:00"},
        {"plan": "PRO", "until": "2099-01-01T00:00:00+00:00", "reason": "courtesy"},
        {"plan": "PRO"},
    ],
    ids=["empty", "unknown-plan", "lowercase-plan", "no-zone", "extra-field", "no-until"],
)
async def test_a_malformed_body_is_a_422_and_writes_nothing(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
    body: dict[str, Any],
) -> None:
    user_id, _ = await _user(pg_session_factory)

    response = await admin.put(_plan(user_id), json=body)

    assert response.status_code == 422, response.text
    assert await _stored(pg_session_factory, user_id) == ("FREE", None)
    assert await _records(pg_session_factory, user_id) == []
