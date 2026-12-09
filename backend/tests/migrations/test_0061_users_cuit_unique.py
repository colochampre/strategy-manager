"""Migration ``0061`` -- one live account per CUIT (account-uniqueness AU.1, S1).

* A unique index on ``users (cuit)`` refuses a second account with the same CUIT.
* Accounts holding no CUIT never collide: NULLs are distinct, so any number of
  users without a profile, and every deleted account, coexist.
* The downgrade drops the index and changes no row.

Real PostgreSQL, one database per scenario, seeded at ``0060``.
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator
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
_DB_NAME = "strategy_manager_test_users_cuit_unique"
_INDEX = "ux_users_cuit"
_CUIT = "20123456786"


def _alembic(database_url: str, *args: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_BACKEND_DIR),
        env={**os.environ, "DATABASE_URL": database_url, "DRY_RUN": "false"},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")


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


def _seed_user(database_url: str, email: str, cuit: str | None = None) -> UUID:
    user_id = uuid4()
    _query(
        database_url,
        "INSERT INTO users (id, email) VALUES (:id, :email)",
        {"id": user_id, "email": email},
    )
    if cuit is not None:
        _give(database_url, user_id, cuit)
    return user_id


def _give(database_url: str, user_id: UUID, cuit: str) -> None:
    _query(
        database_url,
        "UPDATE users SET first_name = 'Ana', last_name = 'Perez', cuit = :cuit, "
        "country = 'AR', adult_declared_at = now(), truthful_declared_at = now() "
        "WHERE id = :id",
        {"cuit": cuit, "id": user_id},
    )


def _index_exists(database_url: str) -> bool:
    return bool(
        _query(database_url, "SELECT 1 FROM pg_indexes WHERE indexname = :n", {"n": _INDEX})
    )


@pytest.fixture
def at_0060() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0060") as url:
        yield url


def test_upgrade_creates_the_unique_index_and_changes_no_user(at_0060: str) -> None:
    _seed_user(at_0060, "first@example.com", _CUIT)
    before = _query(at_0060, "SELECT id, email, cuit FROM users")
    assert not _index_exists(at_0060)

    _alembic(at_0060, "upgrade", "0061")

    assert _index_exists(at_0060)
    assert _query(at_0060, "SELECT id, email, cuit FROM users") == before


def test_a_second_account_cannot_hold_a_cuit_the_first_holds(at_0060: str) -> None:
    _seed_user(at_0060, "first@example.com", _CUIT)
    second = _seed_user(at_0060, "second@example.com")
    _alembic(at_0060, "upgrade", "0061")

    with pytest.raises(DBAPIError) as caught:
        _give(at_0060, second, _CUIT)

    assert getattr(caught.value.orig.__cause__, "constraint_name", None) == _INDEX  # type: ignore[union-attr]


def test_accounts_without_a_cuit_never_collide(at_0060: str) -> None:
    _alembic(at_0060, "upgrade", "0061")

    _seed_user(at_0060, "first@example.com")
    _seed_user(at_0060, "second@example.com")

    assert _query(at_0060, "SELECT count(*) FROM users WHERE cuit IS NULL") == [(2,)]


def test_downgrade_drops_the_index_and_the_upgrade_runs_again(at_0060: str) -> None:
    _alembic(at_0060, "upgrade", "0061")
    _seed_user(at_0060, "first@example.com", _CUIT)

    _alembic(at_0060, "downgrade", "0060")

    assert not _index_exists(at_0060)
    assert _query(at_0060, "SELECT cuit FROM users") == [(_CUIT,)]

    _alembic(at_0060, "upgrade", "0061")

    assert _index_exists(at_0060)
