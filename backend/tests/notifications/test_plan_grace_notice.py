"""The notices of a plan that lapses [DB] (paid-plans PP.4, D9).

A user whose stored plan is paid and whose ``plan_until`` has passed gets two NOTICE items,
read at request time and stored nowhere, each present once its instant has come:

* ``plan-grace:<plan_until>:started``, ``PLAN_GRACE_STARTED``, at ``plan_until``;
* ``plan-grace:<plan_until>:ending``, ``PLAN_GRACE_ENDING``, six days after it, a day before
  the grace ends.

``detail`` is ``{"plan": ..., "grace_until": ...}``, strings. A renewal (a new date) moves
them, a move to Free removes them, and the admin and a deleted account get none.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.identity.domain.plan import GRACE
from strategy_manager.main import create_app
from strategy_manager.notifications.infrastructure.router import get_clock
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import get_settings
from tests.identity_auth import ADMIN_HEADERS, OTHER_HEADERS, act_as, sign_in_as_admin
from tests.notifications.test_notifications_router import ITEM_KEYS, _get, _unseen
from tests.owner import OWNER_ID, seed_other_user, seed_owner

pytestmark = pytest.mark.integration

UNTIL = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
GRACE_ENDS = UNTIL + GRACE
#: The grace ends 2026-12-17T12:00Z; its last UTC day is the 17th, so the notice turns on
#: at the start of the 16th.
ENDING_AT = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ADMIN_HEADERS`` sign in as the admin and ``OTHER_HEADERS`` as a user who is not."""
    sign_in_as_admin(monkeypatch)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.value = now

    def now(self) -> datetime:
        return self.value


@asynccontextmanager
async def _feed(
    factory: async_sessionmaker[AsyncSession], clock: _Clock, user_id: UUID
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"dry_run": False}
    )
    app.dependency_overrides[get_clock] = lambda: clock
    act_as(app, user_id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        yield api


async def _user(
    factory: async_sessionmaker[AsyncSession],
    plan: str = "PRO",
    until: datetime | None = UNTIL,
) -> UUID:
    async with factory() as session:
        user_id = await seed_other_user(session)
        await session.execute(
            text("UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id"),
            {"plan": plan, "until": until, "id": user_id},
        )
        await session.commit()
    return user_id


def _grace(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in body["items"] if i["event"].startswith("PLAN_GRACE_")]


async def _ids(client: AsyncClient, headers: dict[str, str] = OTHER_HEADERS) -> list[str]:
    return sorted(i["id"] for i in _grace(await _get(client, headers=headers)))


def _id(kind: str, until: datetime = UNTIL) -> str:
    return f"plan-grace:{until.isoformat()}:{kind}"


async def test_the_started_notice_has_the_contracted_shape(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory, "PREMIUM")

    async with _feed(pg_session_factory, _Clock(UNTIL + timedelta(hours=1)), user) as client:
        [item] = _grace(await _get(client, headers=OTHER_HEADERS))

    assert set(item) == ITEM_KEYS
    assert item["id"] == _id("started")
    assert (item["kind"], item["event"], item["reason"]) == ("NOTICE", "PLAN_GRACE_STARTED", None)
    assert datetime.fromisoformat(item["occurred_at"]) == UNTIL
    assert item["detail"] == {"plan": "PREMIUM", "grace_until": GRACE_ENDS.isoformat()}
    for empty in ("strategy_id", "strategy_name", "exchange", "venue", "pair", "side", "currency"):
        assert item[empty] is None, empty


async def test_the_ending_notice_has_the_contracted_shape(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(ENDING_AT), user) as client:
        items = {i["event"]: i for i in _grace(await _get(client, headers=OTHER_HEADERS))}

    ending = items["PLAN_GRACE_ENDING"]
    assert ending["id"] == _id("ending")
    assert (ending["kind"], ending["reason"]) == ("NOTICE", None)
    assert datetime.fromisoformat(ending["occurred_at"]) == ENDING_AT
    assert ending["detail"] == {"plan": "PRO", "grace_until": GRACE_ENDS.isoformat()}
    assert sorted(items) == ["PLAN_GRACE_ENDING", "PLAN_GRACE_STARTED"]


@pytest.mark.parametrize(
    ("now", "kinds"),
    [
        (UNTIL - timedelta(seconds=1), ()),
        (UNTIL, ("started",)),
        (ENDING_AT - timedelta(seconds=1), ("started",)),
        (ENDING_AT, ("started", "ending")),
        (GRACE_ENDS + timedelta(days=30), ("started", "ending")),
    ],
    ids=["before-the-date", "the-date", "just-before-ending", "ending", "long-after"],
)
async def test_each_notice_appears_at_its_own_instant_and_not_a_second_before(
    pg_session_factory: async_sessionmaker[AsyncSession],
    now: datetime,
    kinds: tuple[str, ...],
) -> None:
    user = await _user(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(now), user) as client:
        found = await _ids(client)

    assert found == sorted(_id(kind) for kind in kinds)


async def test_a_plan_dated_the_last_second_of_its_day_warns_from_the_day_before_the_last(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    until = datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC)  # grace ends 2026-12-08T23:59:59Z
    user = await _user(pg_session_factory, "PRO", until)
    expected = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)

    async with _feed(
        pg_session_factory, _Clock(expected - timedelta(seconds=1)), user
    ) as client:
        before = await _ids(client)
    async with _feed(pg_session_factory, _Clock(expected), user) as client:
        items = {i["event"]: i for i in _grace(await _get(client, headers=OTHER_HEADERS))}

    assert before == [_id("started", until)]
    assert datetime.fromisoformat(items["PLAN_GRACE_ENDING"]["occurred_at"]) == expected
    assert items["PLAN_GRACE_ENDING"]["id"] == _id("ending", until)


async def test_a_renewal_ends_the_notices_and_the_new_date_starts_its_own(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    renewed = UNTIL + timedelta(days=30)
    clock = _Clock(UNTIL + timedelta(days=2))

    async with _feed(pg_session_factory, clock, user) as client:
        assert await _ids(client) == [_id("started")]
        async with pg_session_factory() as session:
            await session.execute(
                text("UPDATE users SET plan_until = :until WHERE id = :id"),
                {"until": renewed, "id": user},
            )
            await session.commit()
        assert await _ids(client) == []
        clock.value = renewed + timedelta(minutes=1)
        assert await _ids(client) == [_id("started", renewed)]


async def test_a_user_moved_to_free_gets_none(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory, "FREE", None)

    async with _feed(pg_session_factory, _Clock(UNTIL + timedelta(days=3)), user) as client:
        assert await _ids(client) == []


async def test_the_admin_gets_none(pg_session_factory: async_sessionmaker[AsyncSession]) -> None:
    # The owner's row carries the lapsed plan; ADMIN_HEADERS sign in as the admin, so only
    # the admin check can keep the notices away.
    async with pg_session_factory() as session:
        await seed_owner(session)
        await session.execute(
            text("UPDATE users SET plan = 'PRO', plan_until = :until WHERE id = :id"),
            {"until": UNTIL, "id": OWNER_ID},
        )
        await session.commit()

    try:
        async with _feed(
            pg_session_factory, _Clock(UNTIL + timedelta(days=3)), OWNER_ID
        ) as client:
            assert await _ids(client, ADMIN_HEADERS) == []
    finally:
        # The owner's row outlives this module: later ones read the owner as a Free author,
        # and a plan left here would be in force for them until a week after UNTIL.
        async with pg_session_factory() as session:
            await session.execute(
                text("UPDATE users SET plan = 'FREE', plan_until = NULL WHERE id = :id"),
                {"id": OWNER_ID},
            )
            await session.commit()


async def test_a_deleted_account_gets_none(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)
    async with pg_session_factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "display_name = NULL, deleted_at = now() WHERE id = :id"
            ),
            {"id": user},
        )
        await session.commit()

    async with _feed(pg_session_factory, _Clock(UNTIL + timedelta(days=3)), user) as client:
        assert await _ids(client) == []


async def test_the_notices_are_nobody_elses(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _user(pg_session_factory)
    stranger = await _user(pg_session_factory, "FREE", None)

    async with _feed(pg_session_factory, _Clock(UNTIL + timedelta(days=3)), stranger) as client:
        assert await _ids(client) == []


async def test_they_are_listed_under_notice_and_flagged_unseen_from_their_instant(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _user(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(UNTIL + timedelta(days=2)), user) as client:
        notices = await _get(client, headers=OTHER_HEADERS, kind="NOTICE")
        others = await _get(client, headers=OTHER_HEADERS, kind="SAFETY")
        before = await _unseen(client, UNTIL - timedelta(seconds=1), headers=OTHER_HEADERS)
        after = await _unseen(client, UNTIL, headers=OTHER_HEADERS)

    assert [i["event"] for i in _grace(notices)] == ["PLAN_GRACE_STARTED"]
    assert _grace(others) == []
    assert before == ["NOTICE"]
    assert after == []
