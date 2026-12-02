"""Migration ``0053`` -- the plan of a user and the record of every assignment (paid-plans PP.3a).

* ``users.plan`` is ``FREE`` for everyone after the upgrade, with no date; nothing else on a
  user changes.
* A plan other than Free carries the date it runs until, and Free carries none.
* ``plan_assignments`` records each plan the admin assigns: who, to whom, which plan, until
  when, and when.
* The downgrade refuses while anyone holds a plan other than Free, or while any assignment
  is recorded: dropping either would erase a plan, or its record, without a word.

Real PostgreSQL, one database per scenario, seeded at ``0052``.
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
_DB_NAME = "strategy_manager_test_user_plans"
_USER_COLUMNS = "id, email, created_at, last_seen_at, mode, display_name, deleted_at, suspended_at"
_UNTIL = datetime(2027, 1, 1, tzinfo=UTC)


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


def _seed_user(database_url: str, email: str, name: str | None = None) -> UUID:
    user_id = uuid4()
    _query(
        database_url,
        "INSERT INTO users (id, email, display_name) VALUES (:id, :email, :name)",
        {"id": user_id, "email": email, "name": name},
    )
    return user_id


def _record(
    url: str, user_id: UUID, admin_id: UUID, plan: str = "PRO", until: datetime | None = _UNTIL
) -> None:
    _query(
        url,
        "INSERT INTO plan_assignments (id, user_id, plan, plan_until, assigned_by) "
        "VALUES (:id, :user, :plan, :until, :admin)",
        {"id": uuid4(), "user": user_id, "plan": plan, "until": until, "admin": admin_id},
    )


def _has_plan_column(database_url: str) -> bool:
    return bool(
        _query(
            database_url,
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'users' AND column_name = 'plan'",
        )
    )


@pytest.fixture
def at_0052() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0052") as url:
        yield url


@pytest.fixture
def at_0053(at_0052: str) -> str:
    result = _alembic(at_0052, "upgrade", "0053")
    assert result.returncode == 0, result.stderr
    return at_0052


def test_upgrade_puts_everyone_on_free_and_changes_nothing_else(at_0052: str) -> None:
    _seed_user(at_0052, "owner@example.com", "Owner")
    _seed_user(at_0052, "someone@example.com")
    before = _query(at_0052, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email")

    result = _alembic(at_0052, "upgrade", "0053")

    assert result.returncode == 0, result.stderr
    assert _query(at_0052, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email") == before
    assert _query(at_0052, "SELECT DISTINCT plan, plan_until FROM users") == [("FREE", None)]


def test_a_new_user_starts_on_free(at_0053: str) -> None:
    user_id = _seed_user(at_0053, "new@example.com")

    assert _query(
        at_0053, "SELECT plan, plan_until FROM users WHERE id = :id", {"id": user_id}
    ) == [("FREE", None)]


@pytest.mark.parametrize(
    ("plan", "until"),
    [("PRO", _UNTIL), ("PREMIUM", _UNTIL), ("FREE", None)],
)
def test_a_known_plan_with_its_date_rule_is_taken(
    at_0053: str, plan: str, until: datetime | None
) -> None:
    user_id = _seed_user(at_0053, "someone@example.com")

    _query(
        at_0053,
        "UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id",
        {"plan": plan, "until": until, "id": user_id},
    )

    assert _query(at_0053, "SELECT plan FROM users WHERE id = :id", {"id": user_id}) == [(plan,)]


@pytest.mark.parametrize(
    ("plan", "until"),
    [("GOLD", _UNTIL), ("PRO", None), ("PREMIUM", None), ("FREE", _UNTIL)],
    ids=["unknown-plan", "pro-without-date", "premium-without-date", "free-with-date"],
)
def test_a_plan_breaking_the_rules_is_refused(
    at_0053: str, plan: str, until: datetime | None
) -> None:
    user_id = _seed_user(at_0053, "someone@example.com")

    with pytest.raises(DBAPIError, match="ck_users_plan"):
        _query(
            at_0053,
            "UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id",
            {"plan": plan, "until": until, "id": user_id},
        )


def test_an_assignment_is_recorded_with_who_and_when(at_0053: str) -> None:
    admin_id = _seed_user(at_0053, "admin@example.com")
    user_id = _seed_user(at_0053, "someone@example.com")

    _record(at_0053, user_id, admin_id, "PREMIUM", datetime(2027, 3, 1, tzinfo=UTC))

    [(plan, has_until, assigned_by, has_moment)] = _query(
        at_0053,
        "SELECT plan, plan_until IS NOT NULL, assigned_by, assigned_at IS NOT NULL "
        "FROM plan_assignments",
    )
    assert (plan, has_until, assigned_by, has_moment) == ("PREMIUM", True, admin_id, True)


def test_a_revocation_to_free_is_recorded_without_a_date(at_0053: str) -> None:
    admin_id = _seed_user(at_0053, "admin@example.com")
    user_id = _seed_user(at_0053, "someone@example.com")

    _record(at_0053, user_id, admin_id, "FREE", None)

    assert _query(at_0053, "SELECT plan, plan_until FROM plan_assignments") == [("FREE", None)]


@pytest.mark.parametrize(
    ("plan", "until"),
    [("GOLD", _UNTIL), ("PRO", None), ("FREE", _UNTIL)],
    ids=["unknown-plan", "pro-without-date", "free-with-date"],
)
def test_a_record_breaking_the_rules_is_refused(
    at_0053: str, plan: str, until: datetime | None
) -> None:
    admin_id = _seed_user(at_0053, "admin@example.com")
    user_id = _seed_user(at_0053, "someone@example.com")

    with pytest.raises(DBAPIError, match="ck_plan_assignments_plan"):
        _record(at_0053, user_id, admin_id, plan, until)


def test_a_record_for_a_user_that_does_not_exist_is_refused(at_0053: str) -> None:
    admin_id = _seed_user(at_0053, "admin@example.com")

    with pytest.raises(DBAPIError, match="fk_plan_assignments_user"):
        _record(at_0053, uuid4(), admin_id)


def test_downgrade_with_everyone_on_free_and_no_record_keeps_the_users(at_0053: str) -> None:
    _seed_user(at_0053, "owner@example.com", "Owner")
    before = _query(at_0053, "SELECT id, email, display_name FROM users ORDER BY email")

    result = _alembic(at_0053, "downgrade", "0052")

    assert result.returncode == 0, result.stderr
    assert not _has_plan_column(at_0053)
    assert _query(at_0053, "SELECT to_regclass('plan_assignments') IS NULL") == [(True,)]
    assert _query(at_0053, "SELECT id, email, display_name FROM users ORDER BY email") == before


def test_downgrade_refuses_while_anyone_holds_a_paid_plan(at_0053: str) -> None:
    user_id = _seed_user(at_0053, "someone@example.com")
    _query(
        at_0053,
        "UPDATE users SET plan = 'PRO', plan_until = now() + interval '30 days' WHERE id = :id",
        {"id": user_id},
    )

    result = _alembic(at_0053, "downgrade", "0052")

    assert result.returncode != 0
    assert "Refusing to downgrade 0053" in result.stdout + result.stderr
    assert _query(at_0053, "SELECT plan FROM users WHERE id = :id", {"id": user_id}) == [("PRO",)]


def test_downgrade_refuses_while_an_assignment_is_recorded(at_0053: str) -> None:
    admin_id = _seed_user(at_0053, "admin@example.com")
    user_id = _seed_user(at_0053, "someone@example.com")
    _record(at_0053, user_id, admin_id, "FREE", None)

    result = _alembic(at_0053, "downgrade", "0052")

    assert result.returncode != 0
    assert "Refusing to downgrade 0053" in result.stdout + result.stderr
    assert _query(at_0053, "SELECT count(*) FROM plan_assignments") == [(1,)]
