"""The author's note of when their TradingView alert expires (manual-trading MT.1, owner
approval L17).

``PATCH /strategies/{id}`` takes ``tv_alert_expires_on``: an ISO date ``YYYY-MM-DD`` or
null. Sent with a date it sets it, sent as null it clears it, left out it keeps it, and any
calendar date is accepted, past included. Only the author's own ``StrategyView`` carries it:
no other reader's view does. Same bare app, real ``current_user`` and real PostgreSQL as
``test_strategy_authoring_scope.py``, whose world it reuses.
"""

from collections.abc import AsyncIterator
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from tests.identity_auth import ADMIN_HEADERS, OTHER_HEADERS
from tests.strategies.infrastructure.test_strategy_authoring_scope import (  # noqa: F401
    World,
    _create,
    _row,
    _signed_in,
    world,
)

pytestmark = pytest.mark.integration


async def _stored(world: World, strategy_id: UUID) -> date | None:  # noqa: F811
    async with world.factory() as session:
        value = await session.scalar(
            text("SELECT tv_alert_expires_on FROM strategies WHERE id = :id"),
            {"id": strategy_id},
        )
    assert value is None or isinstance(value, date)
    return value


async def _patch(
    world: World,  # noqa: F811
    strategy_id: UUID,
    body: dict[str, Any],
    headers: dict[str, str] = ADMIN_HEADERS,
) -> Any:
    return await world.client.patch(f"/strategies/{strategy_id}", json=body, headers=headers)


async def test_a_new_strategy_has_no_expiry(world: World) -> None:  # noqa: F811
    strategy_id = await _create(world, ADMIN_HEADERS)

    shown = await world.client.get(f"/strategies/{strategy_id}", headers=ADMIN_HEADERS)

    assert "tv_alert_expires_on" in shown.json()
    assert shown.json()["tv_alert_expires_on"] is None


async def test_a_patch_sets_the_date_and_every_view_of_the_author_shows_it(
    world: World,  # noqa: F811
) -> None:
    strategy_id = await _create(world, ADMIN_HEADERS)

    patched = await _patch(world, strategy_id, {"tv_alert_expires_on": "2027-02-28"})

    assert patched.status_code == 200, patched.text
    assert patched.json().get("tv_alert_expires_on") == "2027-02-28"
    assert await _stored(world, strategy_id) == date(2027, 2, 28)
    detail = await world.client.get(f"/strategies/{strategy_id}", headers=ADMIN_HEADERS)
    listed = await world.client.get("/strategies", headers=ADMIN_HEADERS)
    assert detail.json().get("tv_alert_expires_on") == "2027-02-28"
    assert [s.get("tv_alert_expires_on") for s in listed.json()] == ["2027-02-28"]


async def test_a_past_date_is_accepted(world: World) -> None:  # noqa: F811
    strategy_id = await _create(world, ADMIN_HEADERS)

    patched = await _patch(world, strategy_id, {"tv_alert_expires_on": "2020-01-01"})

    assert patched.status_code == 200, patched.text
    assert await _stored(world, strategy_id) == date(2020, 1, 1)


async def test_a_patch_with_null_clears_the_date(world: World) -> None:  # noqa: F811
    strategy_id = await _create(world, ADMIN_HEADERS)
    await _patch(world, strategy_id, {"tv_alert_expires_on": "2027-02-28"})

    patched = await _patch(world, strategy_id, {"tv_alert_expires_on": None})

    assert patched.status_code == 200, patched.text
    assert "tv_alert_expires_on" in patched.json()
    assert patched.json()["tv_alert_expires_on"] is None
    assert await _stored(world, strategy_id) is None


async def test_a_patch_without_the_field_leaves_the_date_as_it_is(
    world: World,  # noqa: F811
) -> None:
    strategy_id = await _create(world, ADMIN_HEADERS)
    await _patch(world, strategy_id, {"tv_alert_expires_on": "2027-02-28"})

    patched = await _patch(world, strategy_id, {"name": "renamed"})

    assert patched.status_code == 200, patched.text
    assert patched.json().get("tv_alert_expires_on") == "2027-02-28"
    assert await _stored(world, strategy_id) == date(2027, 2, 28)


async def test_the_date_alone_leaves_the_description_as_it_is(
    world: World,  # noqa: F811
) -> None:
    strategy_id = await _create(world, ADMIN_HEADERS)
    await _patch(world, strategy_id, {"description": "Recommended: x2."})

    patched = await _patch(world, strategy_id, {"tv_alert_expires_on": "2027-02-28"})

    assert patched.json()["description"] == "Recommended: x2."
    assert patched.json().get("tv_alert_expires_on") == "2027-02-28"


async def test_the_description_patch_still_sets_and_clears_it_and_leaves_the_date(
    world: World,  # noqa: F811
) -> None:
    strategy_id = await _create(world, ADMIN_HEADERS)
    await _patch(world, strategy_id, {"tv_alert_expires_on": "2027-02-28"})

    written = await _patch(world, strategy_id, {"description": "\tRecommended: x2.\r\n"})
    cleared = await _patch(world, strategy_id, {"description": None})

    assert written.json()["description"] == "Recommended: x2."
    assert cleared.json()["description"] is None
    assert cleared.json().get("tv_alert_expires_on") == "2027-02-28"


@pytest.mark.parametrize(
    "malformed",
    ["", "28/02/2027", "2027-2-28", "2027-02-30", "2027-13-01", "tomorrow", 20270228, True],
)
async def test_a_malformed_date_is_a_422_and_changes_nothing(
    world: World,  # noqa: F811
    malformed: object,
) -> None:
    strategy_id = await _create(world, ADMIN_HEADERS)
    await _patch(world, strategy_id, {"tv_alert_expires_on": "2027-02-28"})
    before = await _row(world, strategy_id)

    refused = await _patch(world, strategy_id, {"tv_alert_expires_on": malformed})

    assert refused.status_code == 422
    assert await _row(world, strategy_id) == before
    assert await _stored(world, strategy_id) == date(2027, 2, 28)


async def test_another_users_patch_is_the_404_of_a_strategy_that_does_not_exist(
    world: World,  # noqa: F811
) -> None:
    theirs = await _create(world, ADMIN_HEADERS)
    before = await _row(world, theirs)

    refused = await _patch(world, theirs, {"tv_alert_expires_on": "2027-02-28"}, OTHER_HEADERS)

    assert refused.status_code == 404
    assert await _row(world, theirs) == before


async def test_no_other_reader_sees_the_date(
    world: World,  # noqa: F811
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _create(world, ADMIN_HEADERS)
    async with world.factory() as session:
        await session.execute(
            text("UPDATE users SET display_name = 'Ana Author' WHERE id = :id"),
            {"id": world.admin_id},
        )
        await session.execute(
            text(
                "UPDATE strategies SET visibility = 'PUBLIC', enabled = true, "
                "tv_alert_expires_on = '2027-02-28' WHERE id = :id"
            ),
            {"id": strategy_id},
        )
        await session.commit()
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with pg_session_factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as api:
        listed = await api.get("/api/public/strategies", headers=OTHER_HEADERS)
        page = await api.get(f"/api/public/strategies/{strategy_id}", headers=OTHER_HEADERS)
        theirs = await api.get(f"/api/strategies/{strategy_id}", headers=OTHER_HEADERS)

    assert listed.status_code == 200 and page.status_code == 200, (listed.text, page.text)
    assert [s["id"] for s in listed.json()] == [str(strategy_id)]
    assert "tv_alert_expires_on" not in listed.json()[0]
    assert "tv_alert_expires_on" not in page.json()
    assert "2027-02-28" not in listed.text + page.text
    assert theirs.status_code == 404
    assert "2027-02-28" not in theirs.text
