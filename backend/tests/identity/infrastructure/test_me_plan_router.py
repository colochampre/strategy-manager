"""``GET /api/me/plan`` and ``PUT /api/me/plan/choice`` (paid-plans PP.4, S4-S6, D9), on
real PostgreSQL.

A paid plan stays in force for seven days after its date, the grace. ``GET`` tells the
signed-in user the plan in force, when the grace ends and, only during it, what is active
and what would stay. ``PUT`` saves what stays, only during the grace, only among what is
active and never past the limits of the plan it falls back to; it replaces any earlier
choice, and a choice made for another plan date is not used.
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
from strategy_manager.identity.infrastructure.dependencies import UNAUTHORIZED_DETAIL
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from tests.identity_auth import (
    ADMIN_EMAIL,
    ADMIN_HEADERS,
    FORGED_HEADERS,
    OTHER_EMAIL,
    OTHER_HEADERS,
    sign_in_as_admin,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import ensure_author_subscription, ensure_pool, seed_user
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

PLAN = "/api/me/plan"
CHOICE = "/api/me/plan/choice"
LIMIT = 2  # Free, as the settings default has it (D5)


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)


@pytest.fixture
async def factory(pg_session_factory: Factory) -> Factory:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await seed_user(session, ADMIN_EMAIL)
        await seed_user(session, OTHER_EMAIL)
        await session.commit()
    return pg_session_factory


@pytest.fixture
async def client(factory: Factory) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=OTHER_HEADERS
    ) as api:
        yield api


async def _other_id(factory: Factory) -> UUID:
    async with factory() as session:
        return UUID(
            str(
                (
                    await session.execute(
                        text("SELECT id FROM users WHERE email = :e"), {"e": OTHER_EMAIL}
                    )
                ).scalar_one()
            )
        )


async def _plan(factory: Factory, email: str, plan: str, until: datetime | None) -> None:
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET plan = :plan, plan_until = :until WHERE email = :e"),
            {"plan": plan, "until": until, "e": email},
        )
        await session.commit()


def _lapsed(days: float = 1) -> datetime:
    """A plan date that passed ``days`` ago: inside the grace."""
    return datetime.now(UTC) - timedelta(days=days)


async def _own_strategies(factory: Factory, count: int) -> list[UUID]:
    """``count`` active strategies of the signed-in user, a minute apart, oldest first."""
    author = await _other_id(factory)
    ids = []
    for index in range(count):
        strategy_id = await seeds.strategy(factory, author_id=author)
        async with factory() as session:
            await session.execute(
                text("UPDATE strategies SET created_at = :at WHERE id = :id"),
                {
                    "at": datetime.now(UTC) - timedelta(days=30) + timedelta(minutes=index),
                    "id": strategy_id,
                },
            )
            await session.commit()
        ids.append(strategy_id)
    return ids


async def _subscriptions(factory: Factory, count: int) -> list[UUID]:
    """``count`` active subscriptions of the signed-in user to others' strategies."""
    user = await _other_id(factory)
    async with factory() as session:
        pool = await ensure_pool(session, seeds.MARKET, user_id=user)
        await session.commit()
    author, _ = await seeds.user(factory)
    ids = []
    for index in range(count):
        strategy_id = await seeds.strategy(factory, author_id=author)
        ids.append(
            await seeds.subscription(
                factory,
                user,
                strategy_id,
                pool,
                created_at=datetime.now(UTC) - timedelta(days=20 - index),
            )
        )
    return ids


async def _read(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(PLAN)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _choice(strategies: list[UUID], subscriptions: list[UUID]) -> dict[str, Any]:
    return {
        "strategies": [str(s) for s in strategies],
        "subscriptions": [str(s) for s in subscriptions],
    }


@pytest.mark.parametrize(
    ("method", "path"), [("GET", PLAN), ("PUT", CHOICE)], ids=["plan", "choice"]
)
async def test_a_missing_or_forged_assertion_is_a_401(
    client: AsyncClient, method: str, path: str
) -> None:
    client.headers.pop(next(iter(OTHER_HEADERS)))  # the fixture signs in; this must not
    for headers in ({}, FORGED_HEADERS):
        response = await client.request(method, path, headers=headers, json=_choice([], []))

        assert response.status_code == 401
        assert response.json() == {"detail": UNAUTHORIZED_DETAIL}


async def test_a_free_user_reads_free_with_no_grace_and_no_lists(
    client: AsyncClient, factory: Factory
) -> None:
    await _own_strategies(factory, 3)

    body = await _read(client)

    assert body == {
        "plan": "FREE",
        "plan_until": None,
        "grace_until": None,
        "unlimited": False,
        "falls_back_to": None,
        "active": {"strategies": 3, "subscriptions": 0},
        "choice_made": False,
        "strategies": [],
        "subscriptions": [],
    }


async def test_a_plan_that_still_runs_has_no_grace(
    client: AsyncClient, factory: Factory
) -> None:
    until = datetime.now(UTC) + timedelta(days=3)
    await _plan(factory, OTHER_EMAIL, "PRO", until)

    body = await _read(client)

    assert body["plan"] == "PRO"
    assert datetime.fromisoformat(body["plan_until"]) == until
    assert body["grace_until"] is None
    assert body["falls_back_to"] is None
    assert body["strategies"] == [] and body["subscriptions"] == []


async def test_in_the_grace_the_plan_is_still_in_force_and_lists_what_is_active(
    client: AsyncClient, factory: Factory
) -> None:
    until = _lapsed(1)
    await _plan(factory, OTHER_EMAIL, "PREMIUM", until)
    strategies = await _own_strategies(factory, 3)
    subscriptions = await _subscriptions(factory, 3)

    body = await _read(client)

    assert body["plan"] == "PREMIUM"
    assert datetime.fromisoformat(body["plan_until"]) == until
    assert datetime.fromisoformat(body["grace_until"]) == until + GRACE
    assert body["unlimited"] is False
    assert body["falls_back_to"] == {"plan": "FREE", "strategies": LIMIT, "subscriptions": LIMIT}
    assert body["active"] == {"strategies": 3, "subscriptions": 3}
    assert body["choice_made"] is False
    assert [(each["id"], each["kept"]) for each in body["strategies"]] == [
        (str(strategies[0]), True),
        (str(strategies[1]), True),
        (str(strategies[2]), False),
    ]
    assert [(each["id"], each["kept"]) for each in body["subscriptions"]] == [
        (str(subscriptions[0]), True),
        (str(subscriptions[1]), True),
        (str(subscriptions[2]), False),
    ]
    first = body["strategies"][0]
    assert set(first) == {"id", "name", "since", "open_positions", "kept"}
    assert first["open_positions"] == 0
    held = body["subscriptions"][0]
    assert set(held) == {"id", "strategy_name", "author_name", "since", "open_positions", "kept"}
    assert isinstance(held["author_name"], str)


async def test_the_grace_boundary_holds_both_sides(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", datetime.now(UTC) - GRACE + timedelta(minutes=5))
    inside = await _read(client)
    await _plan(factory, OTHER_EMAIL, "PRO", datetime.now(UTC) - GRACE - timedelta(minutes=5))
    outside = await _read(client)

    assert inside["plan"] == "PRO" and inside["grace_until"] is not None
    assert outside["plan"] == "FREE" and outside["grace_until"] is None
    assert outside["falls_back_to"] is None and outside["strategies"] == []


async def test_an_open_position_is_counted_on_the_item_it_went_through(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    user = await _other_id(factory)
    own = (await _own_strategies(factory, 1))[0]
    async with factory() as session:
        await ensure_author_subscription(session, own)
        await session.commit()
    (subscription,) = await _subscriptions(factory, 1)
    async with factory() as session:
        followed = (
            await session.execute(
                text("SELECT strategy_id FROM subscriptions WHERE id = :id"), {"id": subscription}
            )
        ).scalar_one()
    await seeds.open_allocation(factory, user, own)
    await seeds.open_allocation(factory, user, followed, symbol="ETHUSDT")
    await seeds.open_allocation(factory, user, followed, symbol="SOLUSDT")

    body = await _read(client)

    assert [each["open_positions"] for each in body["strategies"]] == [1]
    assert [each["open_positions"] for each in body["subscriptions"]] == [2]


async def test_the_admin_has_no_grace_and_no_lists(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, ADMIN_EMAIL, "PRO", _lapsed(1))
    async with factory() as session:
        admin = (
            await session.execute(
                text("SELECT id FROM users WHERE email = :e"), {"e": ADMIN_EMAIL}
            )
        ).scalar_one()
    await seeds.strategy(factory, author_id=UUID(str(admin)))

    response = await client.get(PLAN, headers=ADMIN_HEADERS)

    body = response.json()
    assert response.status_code == 200
    assert body["unlimited"] is True
    assert body["grace_until"] is None and body["falls_back_to"] is None
    assert body["strategies"] == [] and body["subscriptions"] == []
    assert body["active"]["strategies"] == 1


async def test_saving_a_choice_replaces_the_default_and_the_earlier_choice(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    strategies = await _own_strategies(factory, 3)
    subscriptions = await _subscriptions(factory, 3)

    saved = await client.put(CHOICE, json=_choice(strategies[1:], subscriptions[2:]))
    body = await _read(client)

    assert saved.status_code == 204 and saved.content == b""
    assert body["choice_made"] is True
    assert [each["kept"] for each in body["strategies"]] == [False, True, True]
    assert [each["kept"] for each in body["subscriptions"]] == [False, False, True]

    again = await client.put(CHOICE, json=_choice(strategies[:1], []))
    body = await _read(client)

    assert again.status_code == 204
    assert [each["kept"] for each in body["strategies"]] == [True, False, False]
    assert [each["kept"] for each in body["subscriptions"]] == [False, False, False]
    # Everything active is stored, what the choice keeps and what it leaves out (D11).
    async with factory() as session:
        rows = (await session.execute(text("SELECT count(*) FROM plan_choices"))).scalar_one()
        kept, left_out = (
            await session.execute(
                text(
                    "SELECT count(*) FILTER (WHERE kept), count(*) FILTER (WHERE NOT kept) "
                    "FROM plan_choice_items"
                )
            )
        ).one()
    assert (rows, kept, left_out) == (1, 1, 5)


async def test_an_empty_choice_keeps_nothing(client: AsyncClient, factory: Factory) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    strategies = await _own_strategies(factory, 2)

    saved = await client.put(CHOICE, json=_choice([], []))
    body = await _read(client)

    assert saved.status_code == 204
    assert body["choice_made"] is True
    assert [each["kept"] for each in body["strategies"]] == [False, False]
    # Both are stored as left out, so once the grace is over neither opens (D11).
    async with factory() as session:
        left_out = (
            await session.execute(
                text("SELECT strategy_id FROM plan_choice_items WHERE NOT kept")
            )
        ).scalars()
        assert set(left_out) == set(strategies)


async def test_a_repeated_id_counts_once(client: AsyncClient, factory: Factory) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    strategies = await _own_strategies(factory, 3)

    saved = await client.put(CHOICE, json=_choice([strategies[2]] * 3, []))

    assert saved.status_code == 204, saved.text


async def test_a_renewal_leaves_the_choice_unused(client: AsyncClient, factory: Factory) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    strategies = await _own_strategies(factory, 3)
    await client.put(CHOICE, json=_choice(strategies[2:], []))

    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(2))
    body = await _read(client)

    assert body["choice_made"] is False
    assert [each["kept"] for each in body["strategies"]] == [True, True, False]


@pytest.mark.parametrize("plan_until", [None, "running"], ids=["free", "plan-running"])
async def test_a_choice_outside_the_grace_is_a_409(
    client: AsyncClient, factory: Factory, plan_until: str | None
) -> None:
    if plan_until is not None:
        await _plan(factory, OTHER_EMAIL, "PRO", datetime.now(UTC) + timedelta(days=3))

    response = await client.put(CHOICE, json=_choice([], []))

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {"error": "NOT_IN_GRACE"}


async def test_a_choice_after_the_grace_is_a_409(client: AsyncClient, factory: Factory) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", datetime.now(UTC) - GRACE - timedelta(minutes=5))

    response = await client.put(CHOICE, json=_choice([], []))

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {"error": "NOT_IN_GRACE"}


async def test_the_admin_has_nothing_to_choose(client: AsyncClient, factory: Factory) -> None:
    await _plan(factory, ADMIN_EMAIL, "PRO", _lapsed(1))

    response = await client.put(CHOICE, headers=ADMIN_HEADERS, json=_choice([], []))

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {"error": "NOT_IN_GRACE"}


async def test_not_in_grace_is_told_before_not_active(
    client: AsyncClient, factory: Factory
) -> None:
    response = await client.put(CHOICE, json=_choice([uuid4()], [uuid4()]))

    assert response.json()["detail"] == {"error": "NOT_IN_GRACE"}


async def test_only_the_users_own_active_items_can_be_chosen(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    mine = await _own_strategies(factory, 2)
    (subscription,) = await _subscriptions(factory, 1)
    stranger, _ = await seeds.user(factory)
    theirs = await seeds.strategy(factory, author_id=stranger)
    archived = await seeds.strategy(factory, archived=True, author_id=await _other_id(factory))
    async with factory() as session:
        await session.execute(
            text("UPDATE strategies SET archived_at = now() WHERE id = :id"), {"id": archived}
        )
        await session.commit()

    for strategies, subscriptions in (
        ([theirs], []),
        ([archived], []),
        ([uuid4()], []),
        ([], [uuid4()]),
        ([], [mine[0]]),  # a strategy id where a subscription is wanted
        ([subscription], []),
    ):
        response = await client.put(CHOICE, json=_choice(strategies, subscriptions))

        assert response.status_code == 422, (strategies, subscriptions, response.text)
        assert response.json()["detail"] == {"error": "CHOICE_NOT_ACTIVE"}
    assert (await _read(client))["choice_made"] is False


async def test_a_choice_past_the_limit_of_the_plan_it_falls_back_to_is_refused(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PREMIUM", _lapsed(1))
    strategies = await _own_strategies(factory, LIMIT + 1)
    subscriptions = await _subscriptions(factory, LIMIT + 1)

    over_strategies = await client.put(CHOICE, json=_choice(strategies, []))
    over_subscriptions = await client.put(CHOICE, json=_choice([], subscriptions))
    at_the_limit = await client.put(CHOICE, json=_choice(strategies[:LIMIT], subscriptions[:LIMIT]))

    for response in (over_strategies, over_subscriptions):
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == {"error": "CHOICE_OVER_THE_LIMIT"}
    assert at_the_limit.status_code == 204


async def test_not_active_is_told_before_over_the_limit(
    client: AsyncClient, factory: Factory
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))
    strategies = await _own_strategies(factory, LIMIT)

    response = await client.put(CHOICE, json=_choice([*strategies, uuid4()], []))

    assert response.json()["detail"] == {"error": "CHOICE_NOT_ACTIVE"}


@pytest.mark.parametrize(
    "body",
    [{}, {"strategies": []}, {"strategies": ["x"], "subscriptions": []},
     {"strategies": [], "subscriptions": [], "plan": "PRO"}],
    ids=["empty", "no-subscriptions", "not-a-uuid", "extra-field"],
)
async def test_a_malformed_body_is_a_422_and_stores_nothing(
    client: AsyncClient, factory: Factory, body: dict[str, Any]
) -> None:
    await _plan(factory, OTHER_EMAIL, "PRO", _lapsed(1))

    response = await client.put(CHOICE, json=body)

    assert response.status_code == 422
    async with factory() as session:
        assert (await session.execute(text("SELECT count(*) FROM plan_choices"))).scalar_one() == 0
