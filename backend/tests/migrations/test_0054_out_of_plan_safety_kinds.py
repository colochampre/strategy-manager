"""Migration ``0054`` -- the two safety event kinds of an opening refused for the plan
(paid-plans PP.3b, S4).

``ck_safety_events_kind`` takes ``OPENING_REFUSED_STRATEGY_OUT_OF_PLAN`` and
``OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN`` beside the seven it already took. The
downgrade refuses while an event of either new kind exists, since restoring the
seven-kind check would orphan it; with none it puts the 0047 check back.

PostgreSQL's messages are localized, so a refusal is matched on the constraint's name.
Real PostgreSQL, one database per scenario, seeded at ``0053``.
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.pg_head_schema import migrated_database

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_DB_NAME = "strategy_manager_test_out_of_plan_safety_kinds"
_NEW_KINDS = [
    "OPENING_REFUSED_STRATEGY_OUT_OF_PLAN",
    "OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN",
]
_OLD_KINDS = [
    "STOP_FIRED",
    "STOP_FAILED_CLOSED",
    "STRATEGY_STOPPED_CLOSED",
    "MANUAL_CLOSE",
    "OPENING_REFUSED_LEVERAGE_CAP",
    "OPENING_REFUSED_ACCOUNT_SUSPENDED",
    "OPENING_REFUSED_AUTHOR_SUSPENDED",
]


def _alembic(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_BACKEND_DIR),
        env={**os.environ, "DATABASE_URL": database_url, "DRY_RUN": "false"},
        capture_output=True,
        text=True,
        check=False,
    )


def _query(
    database_url: str, sql: str, params: dict[str, Any] | None = None
) -> list[tuple[Any, ...]]:
    async def run() -> list[tuple[Any, ...]]:
        engine = create_async_engine(database_url, pool_pre_ping=True)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(sql), params or {})
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _refused_opening_event(url: str, kind: str) -> None:
    """One safety event of ``kind`` for a refused opening (a delivery of a world)."""
    from tests.migrations.test_0041_protective_stops import World
    from tests.migrations.test_0044_safety_events import _event

    world = World(url)
    signal, delivery = uuid4(), uuid4()
    _query(
        url,
        "INSERT INTO signals (id, strategy_id, idempotency_key, raw_payload, action, "
        "contracts, position_size, price, symbol, signal_type) VALUES (:id, :s, :k, "
        "'{}'::jsonb, 'buy', 1, 1, 2, 'SOLUSDT.P', 'ENTRY')",
        {"id": signal, "s": world.strategy, "k": str(uuid4())},
    )
    # ``opens`` is NOT NULL since 0052, which 0044's own helper predates.
    _query(
        url,
        "INSERT INTO signal_deliveries (id, signal_id, subscription_id, user_id, opens) "
        "VALUES (:id, :sig, :sub, :u, true)",
        {"id": delivery, "sig": signal, "sub": world.subscription, "u": world.user},
    )
    _event(world, kind=kind, delivery=delivery)


@pytest.fixture
def at_0053() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0053") as url:
        yield url


@pytest.mark.parametrize("kind", _NEW_KINDS)
def test_the_check_takes_the_two_out_of_plan_kinds(at_0053: str, kind: str) -> None:
    result = _alembic(at_0053, "upgrade", "0054")
    assert result.returncode == 0, result.stderr

    _refused_opening_event(at_0053, kind)

    assert _query(at_0053, "SELECT kind FROM safety_events") == [(kind,)]


def test_the_check_still_refuses_an_unknown_kind(at_0053: str) -> None:
    assert _alembic(at_0053, "upgrade", "0054").returncode == 0

    with pytest.raises(DBAPIError) as raised:
        _refused_opening_event(at_0053, "OPENING_REFUSED_SOMETHING")

    assert "ck_safety_events_kind" in str(raised.value)


@pytest.mark.parametrize("kind", _OLD_KINDS)
def test_the_seven_earlier_kinds_still_pass(at_0053: str, kind: str) -> None:
    assert _alembic(at_0053, "upgrade", "0054").returncode == 0

    _refused_opening_event(at_0053, kind)

    assert _query(at_0053, "SELECT kind FROM safety_events") == [(kind,)]


def test_the_downgrade_with_no_such_event_restores_the_seven_kind_check(at_0053: str) -> None:
    assert _alembic(at_0053, "upgrade", "0054").returncode == 0
    result = _alembic(at_0053, "downgrade", "0053")
    assert result.returncode == 0, result.stderr

    with pytest.raises(DBAPIError) as raised:
        _refused_opening_event(at_0053, _NEW_KINDS[0])

    assert "ck_safety_events_kind" in str(raised.value)


@pytest.mark.parametrize("kind", _NEW_KINDS)
def test_the_downgrade_refuses_while_an_out_of_plan_event_exists(at_0053: str, kind: str) -> None:
    assert _alembic(at_0053, "upgrade", "0054").returncode == 0
    _refused_opening_event(at_0053, kind)

    result = _alembic(at_0053, "downgrade", "0053")

    assert result.returncode != 0
    assert "Refusing to downgrade 0054" in result.stdout + result.stderr
    assert _query(at_0053, "SELECT kind FROM safety_events") == [(kind,)]
    assert _query(at_0053, "SELECT version_num FROM alembic_version") == [("0054",)]
