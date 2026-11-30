"""The notices of an expiring TradingView alert [DB] (manual-trading MT.1, owner approval L17).

A strategy's author who wrote down the day their TradingView alert expires
(``strategies.tv_alert_expires_on``) gets two quiet NOTICE items per strategy, each present
once its day has come, by the UTC calendar date of the clock:

* seven days before: ``alert:<strategy>:<expires_on>:7``, ``occurred_at`` that day at 00:00 UTC;
* on the day: ``alert:<strategy>:<expires_on>:0``, ``occurred_at`` the expiry day at 00:00 UTC.

They are computed at read time, from the current rows: they disappear with a changed or
cleared date and with an archived strategy, and nobody but the author ever sees them.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.main import create_app
from strategy_manager.notifications.infrastructure.router import get_clock
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import get_settings
from tests.identity_auth import ADMIN_HEADERS, act_as
from tests.notifications.test_notifications_router import (
    ITEM_KEYS,
    URL,
    _get,
    _ids,
    _unseen,
    _z,
)
from tests.owner import OWNER_ID, seed_other_user
from tests.performance.infrastructure.test_allocation_fills_source import BYBIT
from tests.performance.infrastructure.test_performance_router import _strategy

pytestmark = pytest.mark.integration

EXPIRES = date(2026, 12, 17)
SEVEN_DAYS_BEFORE = datetime(2026, 12, 10, 0, 0, 0, tzinfo=UTC)
ON_THE_DAY = datetime(2026, 12, 17, 0, 0, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.value = now

    def now(self) -> datetime:
        return self.value


def _at(day: str, time: str = "12:00:00") -> datetime:
    return datetime.fromisoformat(f"{day}T{time}+00:00")


@asynccontextmanager
async def _feed(
    factory: async_sessionmaker[AsyncSession], clock: _Clock, user_id: UUID = OWNER_ID
) -> AsyncIterator[AsyncClient]:
    """The app as ``user_id``, its clock the test's own. The settings are a copy."""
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


async def _expiring(
    factory: async_sessionmaker[AsyncSession],
    expires_on: date | None = EXPIRES,
    *,
    archived: bool = False,
) -> UUID:
    strategy_id = await _strategy(factory, BYBIT)
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE strategies SET tv_alert_expires_on = :on, "
                "archived_at = CASE WHEN :archived THEN now() END WHERE id = :id"
            ),
            {"on": expires_on, "archived": archived, "id": strategy_id},
        )
        await session.commit()
    return strategy_id


def _alerts(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in body["items"] if i["event"] == "ALERT_EXPIRING"]


def _ids_of(strategy_id: UUID, *days_before: int) -> list[str]:
    return [f"alert:{strategy_id}:{EXPIRES.isoformat()}:{n}" for n in days_before]


async def _alert_ids(client: AsyncClient, **params: Any) -> list[str]:
    return sorted(i["id"] for i in _alerts(await _get(client, headers=ADMIN_HEADERS, **params)))


async def test_the_seven_day_notice_has_the_contracted_shape(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _expiring(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(_at("2026-12-12"))) as client:
        [item] = _alerts(await _get(client, headers=ADMIN_HEADERS))

    assert set(item) == ITEM_KEYS
    assert item["id"] == f"alert:{strategy_id}:2026-12-17:7"
    assert (item["kind"], item["event"], item["reason"]) == ("NOTICE", "ALERT_EXPIRING", None)
    assert item["strategy_id"] == str(strategy_id)
    assert item["strategy_name"] == f"strategy-{strategy_id}"
    assert item["detail"] == {"expires_on": "2026-12-17", "days_before": "7"}
    assert datetime.fromisoformat(str(item["occurred_at"])) == SEVEN_DAYS_BEFORE
    for empty in (
        "exchange", "venue", "pair", "side", "currency", "entry_price", "exit_price", "pnl",
        "leverage", "close_cause",
    ):  # fmt: skip
        assert item[empty] is None, empty
    assert item["rehearsal"] is False


async def test_the_notice_of_the_day_has_the_contracted_shape(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _expiring(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(_at("2026-12-17"))) as client:
        items = {i["id"]: i for i in _alerts(await _get(client, headers=ADMIN_HEADERS))}

    today = items[f"alert:{strategy_id}:2026-12-17:0"]
    assert today["detail"] == {"expires_on": "2026-12-17", "days_before": "0"}
    assert datetime.fromisoformat(str(today["occurred_at"])) == ON_THE_DAY
    assert (today["kind"], today["reason"], today["strategy_id"]) == (
        "NOTICE",
        None,
        str(strategy_id),
    )
    assert sorted(items) == sorted(_ids_of(strategy_id, 7, 0))


@pytest.mark.parametrize(
    ("now", "days_before"),
    [
        (_at("2026-12-09", "23:59:59"), ()),
        (_at("2026-12-10", "00:00:00"), (7,)),
        (_at("2026-12-16", "23:59:59"), (7,)),
        (_at("2026-12-17", "00:00:00"), (7, 0)),
        (_at("2027-03-01"), (7, 0)),
    ],
    ids=["day-before-the-7", "the-7-edge", "day-before-the-day", "the-day-edge", "long-after"],
)
async def test_each_notice_appears_on_its_own_day_and_not_the_day_before(
    pg_session_factory: async_sessionmaker[AsyncSession],
    now: datetime,
    days_before: tuple[int, ...],
) -> None:
    strategy_id = await _expiring(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(now)) as client:
        found = await _alert_ids(client)

    assert found == sorted(_ids_of(strategy_id, *days_before))


async def test_the_day_is_the_utc_date_whatever_the_offset_of_the_clock(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """23:30 on the 16th at UTC-3 is already the 17th at UTC: both notices."""
    strategy_id = await _expiring(pg_session_factory)
    local = datetime.fromisoformat("2026-12-16T23:30:00-03:00")

    async with _feed(pg_session_factory, _Clock(local)) as client:
        found = await _alert_ids(client)

    assert found == sorted(_ids_of(strategy_id, 7, 0))


async def test_a_strategy_with_no_date_gives_none(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _expiring(pg_session_factory, None)

    async with _feed(pg_session_factory, _Clock(_at("2027-03-01"))) as client:
        assert await _alert_ids(client) == []


async def test_an_archived_strategy_gives_none(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _expiring(pg_session_factory, archived=True)

    async with _feed(pg_session_factory, _Clock(_at("2027-03-01"))) as client:
        assert await _alert_ids(client) == []


async def test_changing_or_clearing_the_date_moves_or_removes_the_notices(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _expiring(pg_session_factory)
    clock = _Clock(_at("2026-12-20"))

    async with _feed(pg_session_factory, clock) as client:
        assert await _alert_ids(client) == sorted(_ids_of(strategy_id, 7, 0))
        async with pg_session_factory() as session:
            await session.execute(
                text("UPDATE strategies SET tv_alert_expires_on = '2027-01-31' WHERE id = :id"),
                {"id": strategy_id},
            )
            await session.commit()
        assert await _alert_ids(client) == []
        async with pg_session_factory() as session:
            await session.execute(
                text("UPDATE strategies SET tv_alert_expires_on = NULL WHERE id = :id"),
                {"id": strategy_id},
            )
            await session.commit()
        clock.value = _at("2027-03-01")
        assert await _alert_ids(client) == []


async def test_only_the_author_gets_the_notices(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _expiring(pg_session_factory)
    async with pg_session_factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    clock = _Clock(_at("2026-12-20"))

    async with _feed(pg_session_factory, clock, user_id=other) as client:
        theirs = await _get(client, headers=ADMIN_HEADERS)
    async with _feed(pg_session_factory, clock, user_id=OWNER_ID) as client:
        authors = await _alert_ids(client)

    assert _alerts(theirs) == []
    assert str(strategy_id) not in str(theirs)
    assert authors == sorted(_ids_of(strategy_id, 7, 0))


async def test_the_notices_are_listed_under_notice_and_under_no_other_kind(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _expiring(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(_at("2026-12-20"))) as client:
        notices = await _get(client, headers=ADMIN_HEADERS, kind="NOTICE")
        operations = await _get(client, headers=ADMIN_HEADERS, kind="OPERATION")
        safety = await _get(client, headers=ADMIN_HEADERS, kind="SAFETY")

    assert sorted(_ids(notices)) == sorted(_ids_of(strategy_id, 7, 0))
    assert _alerts(operations) == [] and _alerts(safety) == []


async def test_the_notices_page_with_the_cursor_newest_first(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _expiring(pg_session_factory)
    other = await _expiring(pg_session_factory, date(2026, 12, 18))
    seen: list[str] = []

    async with _feed(pg_session_factory, _Clock(_at("2026-12-20"))) as client:
        cursor: str | None = None
        for _ in range(10):
            extra: dict[str, Any] = {} if cursor is None else {"cursor": cursor}
            page = await _get(client, headers=ADMIN_HEADERS, kind="NOTICE", limit=1, **extra)
            assert len(page["items"]) <= 1
            seen += _ids(page)
            cursor = page["next_cursor"]
            if cursor is None:
                break

    assert seen == [
        f"alert:{other}:2026-12-18:0",
        f"alert:{strategy_id}:2026-12-17:0",
        f"alert:{other}:2026-12-18:7",
        f"alert:{strategy_id}:2026-12-17:7",
    ]
    assert cursor is None


async def test_the_notices_count_as_unseen_by_their_own_instants(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _expiring(pg_session_factory)

    async with _feed(pg_session_factory, _Clock(_at("2026-12-12"))) as client:
        before = await _unseen(client, datetime(2026, 12, 9, tzinfo=UTC), headers=ADMIN_HEADERS)
        after = await _unseen(client, datetime(2026, 12, 11, tzinfo=UTC), headers=ADMIN_HEADERS)
        raw = await client.get(
            "/api/notifications/unseen",
            headers=ADMIN_HEADERS,
            params={"since": _z(datetime(2026, 12, 9, tzinfo=UTC))},
        )

    assert before == ["NOTICE"]
    assert after == []
    assert raw.status_code == 200
    assert URL.endswith("/notifications")
