"""Migration ``0055`` -- the seat survey (paid-plans PP.2, D8).

* ``user_seats`` keeps, per user, whether they hold an Access seat, the last sign-in
  Cloudflare reported, and for a seat lost, when and why (``MARGIN`` or ``EXPIRED``).
* ``seat_surveys`` keeps the survey as a whole in one row: when it was observed and how
  many seats were held.
* Upgrading changes nothing of a user and stores no survey.
* Downgrading drops both tables cleanly.

Real PostgreSQL, one database per scenario, seeded at ``0054``. PostgreSQL's messages are
localized, so a refusal is matched by the constraint's name.
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.pg_head_schema import migrated_database

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_DB_NAME = "strategy_manager_test_seat_survey"
_USER_COLUMNS = "id, email, created_at, last_seen_at, mode, display_name, deleted_at, plan"
_AT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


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


def _seed_user(database_url: str, email: str) -> UUID:
    user_id = uuid4()
    _query(
        database_url,
        "INSERT INTO users (id, email) VALUES (:id, :email)",
        {"id": user_id, "email": email},
    )
    return user_id


def _seat(
    url: str,
    user_id: UUID,
    *,
    held: bool = True,
    last_sign_in: datetime | None = _AT,
    lost_at: datetime | None = None,
    lost_reason: str | None = None,
) -> None:
    _query(
        url,
        "INSERT INTO user_seats (user_id, held, last_sign_in, lost_at, lost_reason, observed_at) "
        "VALUES (:user, :held, :sign_in, :lost_at, :reason, :observed)",
        {
            "user": user_id,
            "held": held,
            "sign_in": last_sign_in,
            "lost_at": lost_at,
            "reason": lost_reason,
            "observed": _AT,
        },
    )


def _survey(url: str, survey_id: int, held: int) -> None:
    _query(
        url,
        "INSERT INTO seat_surveys (id, observed_at, held) VALUES (:id, :at, :held)",
        {"id": survey_id, "at": _AT, "held": held},
    )


def _has_tables(url: str) -> bool:
    return _query(
        url, "SELECT to_regclass('user_seats') IS NOT NULL, to_regclass('seat_surveys') IS NOT NULL"
    ) == [(True, True)]


@pytest.fixture
def at_0054() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0054") as url:
        yield url


@pytest.fixture
def at_0055(at_0054: str) -> str:
    result = _alembic(at_0054, "upgrade", "0055")
    assert result.returncode == 0, result.stderr
    return at_0054


def test_upgrade_adds_the_two_tables_empty_and_changes_no_user(at_0054: str) -> None:
    _seed_user(at_0054, "owner@example.com")
    before = _query(at_0054, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email")

    result = _alembic(at_0054, "upgrade", "0055")

    assert result.returncode == 0, result.stderr
    assert _has_tables(at_0054)
    assert _query(at_0054, "SELECT count(*) FROM user_seats") == [(0,)]
    assert _query(at_0054, "SELECT count(*) FROM seat_surveys") == [(0,)]
    assert _query(at_0054, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email") == before


def test_a_held_seat_and_a_lost_seat_are_stored(at_0055: str) -> None:
    held = _seed_user(at_0055, "held@example.com")
    lost = _seed_user(at_0055, "lost@example.com")
    never = _seed_user(at_0055, "never@example.com")

    _seat(at_0055, held)
    _seat(at_0055, lost, held=False, lost_at=_AT, lost_reason="MARGIN")
    _seat(at_0055, never, held=False, last_sign_in=None)

    rows = _query(
        at_0055,
        "SELECT held, last_sign_in IS NOT NULL, lost_at IS NOT NULL, lost_reason "
        "FROM user_seats ORDER BY user_id = :held DESC, user_id = :lost DESC",
        {"held": held, "lost": lost},
    )
    assert rows == [
        (True, True, False, None),
        (False, True, True, "MARGIN"),
        (False, False, False, None),
    ]


def test_a_user_has_one_seat_row(at_0055: str) -> None:
    user_id = _seed_user(at_0055, "someone@example.com")
    _seat(at_0055, user_id)

    with pytest.raises(DBAPIError, match="pk_user_seats"):
        _seat(at_0055, user_id)


def test_a_seat_for_a_user_that_does_not_exist_is_refused(at_0055: str) -> None:
    with pytest.raises(DBAPIError, match="fk_user_seats_user"):
        _seat(at_0055, uuid4())


def test_expired_is_a_known_reason(at_0055: str) -> None:
    user_id = _seed_user(at_0055, "someone@example.com")

    _seat(at_0055, user_id, held=False, lost_at=_AT, lost_reason="EXPIRED")

    assert _query(at_0055, "SELECT lost_reason FROM user_seats") == [("EXPIRED",)]


def test_an_unknown_reason_is_refused(at_0055: str) -> None:
    user_id = _seed_user(at_0055, "someone@example.com")

    with pytest.raises(DBAPIError, match="ck_user_seats_lost_reason"):
        _seat(at_0055, user_id, held=False, lost_at=_AT, lost_reason="BANNED")


@pytest.mark.parametrize(
    ("lost_at", "reason"),
    [(_AT, None), (None, "MARGIN")],
    ids=["date-without-reason", "reason-without-date"],
)
def test_a_loss_is_a_date_and_a_reason_together(
    at_0055: str, lost_at: datetime | None, reason: str | None
) -> None:
    user_id = _seed_user(at_0055, "someone@example.com")

    with pytest.raises(DBAPIError, match="ck_user_seats_lost_whole"):
        _seat(at_0055, user_id, held=False, lost_at=lost_at, lost_reason=reason)


def test_a_held_seat_has_no_loss(at_0055: str) -> None:
    user_id = _seed_user(at_0055, "someone@example.com")

    with pytest.raises(DBAPIError, match="ck_user_seats_held_has_no_loss"):
        _seat(at_0055, user_id, held=True, lost_at=_AT, lost_reason="MARGIN")


def test_the_survey_is_one_row(at_0055: str) -> None:
    _survey(at_0055, 1, 4)

    with pytest.raises(DBAPIError, match="pk_seat_surveys"):
        _survey(at_0055, 1, 5)
    with pytest.raises(DBAPIError, match="ck_seat_surveys_single_row"):
        _survey(at_0055, 2, 5)


def test_a_survey_cannot_hold_a_negative_count(at_0055: str) -> None:
    with pytest.raises(DBAPIError, match="ck_seat_surveys_held"):
        _survey(at_0055, 1, -1)


def test_downgrade_drops_both_tables_and_keeps_the_users(at_0055: str) -> None:
    user_id = _seed_user(at_0055, "owner@example.com")
    _seat(at_0055, user_id)
    _survey(at_0055, 1, 1)
    before = _query(at_0055, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email")

    result = _alembic(at_0055, "downgrade", "0054")

    assert result.returncode == 0, result.stderr
    assert _query(
        at_0055, "SELECT to_regclass('user_seats') IS NULL, to_regclass('seat_surveys') IS NULL"
    ) == [(True, True)]
    assert _query(at_0055, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email") == before
