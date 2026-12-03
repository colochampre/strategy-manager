"""The seat survey on ``/users`` (paid-plans PP.2, S2, D8), on real PostgreSQL.

``GET /api/admin/users`` gives each user their stored ``seat``: held or not, and for a seat
lost when and why; ``null`` when no survey has run for them. ``GET /api/admin/users/seats``
answers the strip: the seats held out of the limit, by plan in force, the margin, and how
many users hold none. Both read what the margin job stored; neither calls Cloudflare.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import get_settings
from tests.identity_auth import ADMIN_HEADERS, OTHER_HEADERS, seed_admin, sign_in_as_admin
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

USERS = "/api/admin/users"
SEATS = f"{USERS}/seats"

OBSERVED = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
LOST_AT = OBSERVED - timedelta(hours=3)
FUTURE = datetime.now(UTC) + timedelta(days=30)
#: A plan date whose grace (seven days) is over too: the plan counts as Free.
PAST = datetime.now(UTC) - timedelta(days=8)


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)


@pytest.fixture
async def admin(
    pg_session_factory: Factory,  # noqa: F811
) -> AsyncIterator[AsyncClient]:
    async with pg_session_factory() as session:
        await session.execute(text("DELETE FROM user_seats"))
        await session.execute(text("DELETE FROM seat_surveys"))
        await session.commit()
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=ADMIN_HEADERS
    ) as client:
        yield client


async def _user(
    factory: Factory, plan: str = "FREE", until: datetime | None = None
) -> tuple[UUID, str]:
    email = f"seat-{uuid4().hex}@example.com"
    async with factory() as session:
        user_id = await seed_user(session, email)
        if plan != "FREE":
            await session.execute(
                text("UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id"),
                {"plan": plan, "until": until, "id": user_id},
            )
        await session.commit()
    return user_id, email


async def _admin_id(factory: Factory) -> UUID:
    async with factory() as session:
        admin_id = await seed_admin(session)
        await session.commit()
        return admin_id


async def _seat(
    factory: Factory,
    user_id: UUID,
    *,
    held: bool = True,
    lost_at: datetime | None = None,
    reason: str | None = None,
) -> None:
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO user_seats (user_id, held, lost_at, lost_reason, observed_at) "
                "VALUES (:id, :held, :lost_at, :reason, :observed)"
            ),
            {
                "id": user_id,
                "held": held,
                "lost_at": lost_at,
                "reason": reason,
                "observed": OBSERVED,
            },
        )
        await session.commit()


async def _survey(factory: Factory, held: int) -> None:
    async with factory() as session:
        await session.execute(
            text("INSERT INTO seat_surveys (id, observed_at, held) VALUES (1, :at, :held)"),
            {"at": OBSERVED, "held": held},
        )
        await session.commit()


async def _listed(admin: AsyncClient) -> dict[str, dict[str, Any]]:
    response = await admin.get(USERS)
    assert response.status_code == 200, response.text
    return {each["email"]: each for each in response.json()}


async def _strip(admin: AsyncClient) -> dict[str, Any]:
    response = await admin.get(SEATS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# --- each user's seat ---------------------------------------------------------------


async def test_a_user_no_survey_has_run_for_has_a_null_seat(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    _, email = await _user(pg_session_factory)

    assert (await _listed(admin))[email]["seat"] is None


async def test_a_held_seat_is_listed_as_held_with_no_loss(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    user_id, email = await _user(pg_session_factory)
    await _seat(pg_session_factory, user_id)

    assert (await _listed(admin))[email]["seat"] == {
        "held": True,
        "lost_at": None,
        "lost_reason": None,
    }


@pytest.mark.parametrize("reason", ["MARGIN", "EXPIRED"])
async def test_a_lost_seat_says_since_when_and_why(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
    reason: str,
) -> None:
    user_id, email = await _user(pg_session_factory)
    await _seat(pg_session_factory, user_id, held=False, lost_at=LOST_AT, reason=reason)

    seat = (await _listed(admin))[email]["seat"]

    assert seat == {
        "held": False,
        "lost_at": LOST_AT.isoformat().replace("+00:00", "Z"),
        "lost_reason": reason,
    }


async def test_a_user_who_never_held_a_seat_is_not_held_with_no_loss(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    user_id, email = await _user(pg_session_factory)
    await _seat(pg_session_factory, user_id, held=False)

    assert (await _listed(admin))[email]["seat"] == {
        "held": False,
        "lost_at": None,
        "lost_reason": None,
    }


# --- the strip ----------------------------------------------------------------------


async def test_with_no_survey_the_strip_is_empty_and_still_names_the_limit_and_margin(
    admin: AsyncClient,
) -> None:
    settings = get_settings()

    assert await _strip(admin) == {
        "observed_at": None,
        "limit": settings.access_seat_limit,
        "margin": settings.access_seat_margin,
        "held": 0,
        "held_by_plan": {"ADMIN": 0, "PREMIUM": 0, "PRO": 0, "FREE": 0},
        "users_without_seat": 0,
        "free_limits": {
            "strategies": settings.plan_free_strategies,
            "subscriptions": settings.plan_free_subscriptions,
        },
    }


async def test_the_strip_counts_the_held_seats_by_plan_in_force(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    factory = pg_session_factory
    await _seat(factory, await _admin_id(factory))
    premium, _ = await _user(factory, "PREMIUM", FUTURE)
    pro, _ = await _user(factory, "PRO", FUTURE)
    pro_too, _ = await _user(factory, "PRO", FUTURE)
    lapsed, _ = await _user(factory, "PRO", PAST)
    free, _ = await _user(factory, "FREE")
    for user_id in (premium, pro, pro_too, lapsed, free):
        await _seat(factory, user_id)
    # Seven seats are held: one is nobody's, and counts as Free.
    await _survey(factory, held=7)
    settings = get_settings()

    assert await _strip(admin) == {
        "observed_at": OBSERVED.isoformat().replace("+00:00", "Z"),
        "limit": settings.access_seat_limit,
        "margin": settings.access_seat_margin,
        "held": 7,
        "held_by_plan": {"ADMIN": 1, "PREMIUM": 1, "PRO": 2, "FREE": 3},
        "users_without_seat": 0,
        "free_limits": {
            "strategies": settings.plan_free_strategies,
            "subscriptions": settings.plan_free_subscriptions,
        },
    }


async def test_the_four_buckets_always_sum_to_the_seats_held(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    factory = pg_session_factory
    for plan, until in (("FREE", None), ("PRO", FUTURE), ("PREMIUM", FUTURE), ("PRO", PAST)):
        user_id, _ = await _user(factory, plan, until)
        await _seat(factory, user_id)
    await _survey(factory, held=9)

    strip = await _strip(admin)

    assert sum(strip["held_by_plan"].values()) == strip["held"] == 9


async def test_users_without_a_seat_are_the_stored_not_held_ones_and_no_deleted_account(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    factory = pg_session_factory
    held, _ = await _user(factory)
    lost, _ = await _user(factory)
    never, _ = await _user(factory)
    deleted, _ = await _user(factory)
    unsurveyed, _ = await _user(factory)
    await _seat(factory, held)
    await _seat(factory, lost, held=False, lost_at=LOST_AT, reason="MARGIN")
    await _seat(factory, never, held=False)
    await _seat(factory, deleted, held=False)
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "deleted_at = now() WHERE id = :id"
            ),
            {"id": deleted},
        )
        await session.commit()
    await _survey(factory, held=1)

    strip = await _strip(admin)

    # ``unsurveyed`` has no stored seat, so nothing is known of it: it is not counted.
    assert unsurveyed is not None
    assert strip["users_without_seat"] == 2
    assert strip["held"] == 1


async def test_a_deleted_account_holding_a_seat_counts_as_nobodys_and_free(
    pg_session_factory: Factory,  # noqa: F811
    admin: AsyncClient,
) -> None:
    factory = pg_session_factory
    deleted, _ = await _user(factory, "PREMIUM", FUTURE)
    await _seat(factory, deleted)
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "deleted_at = now() WHERE id = :id"
            ),
            {"id": deleted},
        )
        await session.commit()
    await _survey(factory, held=1)

    strip = await _strip(admin)

    assert strip["held_by_plan"] == {"ADMIN": 0, "PREMIUM": 0, "PRO": 0, "FREE": 1}


async def test_the_strip_is_the_admins_alone(admin: AsyncClient) -> None:
    response = await admin.get(SEATS, headers=OTHER_HEADERS)

    assert response.status_code == 403


async def test_the_seats_route_is_not_taken_for_a_user(admin: AsyncClient) -> None:
    """``/users/seats`` is its own route, not a user id the list's siblings would parse."""
    response = await admin.get(SEATS)

    assert response.status_code == 200
    assert set(response.json()) == {
        "observed_at",
        "limit",
        "margin",
        "held",
        "held_by_plan",
        "users_without_seat",
        "free_limits",
    }


async def test_free_limits_are_the_servers_own_settings(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    """The panel's "back to Free" sentence names these numbers: they are the settings the
    limits are enforced with, never a copy the panel keeps (a changed setting would leave
    it behind)."""
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"plan_free_strategies": 5, "plan_free_subscriptions": 7}
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=ADMIN_HEADERS
    ) as client:
        response = await client.get(SEATS)

    assert response.status_code == 200, response.text
    assert response.json()["free_limits"] == {"strategies": 5, "subscriptions": 7}
