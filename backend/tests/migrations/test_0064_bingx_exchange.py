"""Migration ``0064`` -- BingX in the schema (bingx BX.2).

* Every ``ck_<table>_exchange`` CHECK accepts ``bingx`` and keeps the four
  exchanges it already named. No row changes.
* The downgrade recreates the CHECKs without ``bingx``, and refuses while a
  BingX key is stored: it would leave a key for an exchange the schema no
  longer knows.

Real PostgreSQL, one database per scenario, seeded at ``0063``.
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
_DB_NAME = "strategy_manager_test_bingx_exchange"
_EXCHANGE_TABLES = (
    "capital_pools",
    "execution_attempts",
    "ledger_entries",
    "pool_balance_snapshots",
    "reconciliation_discrepancies",
    "reservations",
    "strategies",
)
_KEPT = ("'pionex'", "'bybit'", "'binance'", "'okx'")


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


def _seed_user(database_url: str) -> UUID:
    user_id = uuid4()
    _query(
        database_url,
        "INSERT INTO users (id, email) VALUES (:id, :email)",
        {"id": user_id, "email": f"{user_id}@example.com"},
    )
    return user_id


def _pool(database_url: str, user_id: UUID, exchange: str) -> None:
    _query(
        database_url,
        "INSERT INTO capital_pools (user_id, exchange, venue, settlement_currency, "
        "min_order_size) VALUES (:user_id, :exchange, 'usdt-m', 'USDT', 0.001)",
        {"user_id": user_id, "exchange": exchange},
    )


def _credential(database_url: str, user_id: UUID, exchange: str) -> None:
    _query(
        database_url,
        "INSERT INTO exchange_credentials (user_id, exchange, label, is_active, wrapped_dek, "
        "dek_nonce, api_key_ciphertext, api_key_nonce, api_secret_ciphertext, "
        "api_secret_nonce, api_key_last4, trade_capable, trade_capability_source, "
        "withdraw_check) VALUES (:user_id, :exchange, 'main', true, '\\x00', '\\x00', "
        "'\\x00', '\\x00', '\\x00', '\\x00', 'wxyz', true, 'UNRECORDED', 'UNRECORDED')",
        {"user_id": user_id, "exchange": exchange},
    )


def _exchange_checks(database_url: str) -> dict[str, str]:
    """Each ``ck_<table>_exchange`` CHECK's table and definition."""
    rows = _query(
        database_url,
        "SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE contype = 'c' AND conname = 'ck_' || conrelid::regclass::text || '_exchange'",
    )
    return {table: definition for table, definition in rows}


def _version(database_url: str) -> list[tuple[Any, ...]]:
    return _query(database_url, "SELECT version_num FROM alembic_version")


@pytest.fixture
def at_0063() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0063") as url:
        yield url


def test_every_exchange_check_accepts_bingx_and_keeps_the_others(at_0063: str) -> None:
    assert set(_exchange_checks(at_0063)) == set(_EXCHANGE_TABLES)
    assert not any("bingx" in definition for definition in _exchange_checks(at_0063).values())

    _alembic(at_0063, "upgrade", "0064")

    checks = _exchange_checks(at_0063)
    assert set(checks) == set(_EXCHANGE_TABLES)
    for table, definition in checks.items():
        assert "'bingx'" in definition, table
        for kept in _KEPT:
            assert kept in definition, (table, kept)


def test_a_bingx_pool_is_refused_before_and_stored_after(at_0063: str) -> None:
    user_id = _seed_user(at_0063)
    with pytest.raises(DBAPIError):
        _pool(at_0063, user_id, "bingx")

    _alembic(at_0063, "upgrade", "0064")
    _pool(at_0063, user_id, "bingx")

    assert _query(at_0063, "SELECT exchange FROM capital_pools") == [("bingx",)]


def test_the_upgrade_changes_no_row(at_0063: str) -> None:
    user_id = _seed_user(at_0063)
    _pool(at_0063, user_id, "okx")
    _credential(at_0063, user_id, "bybit")
    before = (
        _query(at_0063, "SELECT id, exchange, venue FROM capital_pools"),
        _query(at_0063, "SELECT id, exchange, is_active FROM exchange_credentials"),
    )

    _alembic(at_0063, "upgrade", "0064")

    assert (
        _query(at_0063, "SELECT id, exchange, venue FROM capital_pools"),
        _query(at_0063, "SELECT id, exchange, is_active FROM exchange_credentials"),
    ) == before


def test_downgrade_removes_bingx_and_the_upgrade_runs_again(at_0063: str) -> None:
    _alembic(at_0063, "upgrade", "0064")

    _alembic(at_0063, "downgrade", "0063")

    checks = _exchange_checks(at_0063)
    assert set(checks) == set(_EXCHANGE_TABLES)
    assert not any("bingx" in definition for definition in checks.values())
    assert _version(at_0063) == [("0063",)]

    _alembic(at_0063, "upgrade", "0064")

    assert all("'bingx'" in definition for definition in _exchange_checks(at_0063).values())


def test_downgrade_refuses_while_a_bingx_key_is_stored_and_changes_nothing(
    at_0063: str,
) -> None:
    _alembic(at_0063, "upgrade", "0064")
    _credential(at_0063, _seed_user(at_0063), "bingx")

    with pytest.raises(RuntimeError, match="BingX"):
        _alembic(at_0063, "downgrade", "0063")

    assert _version(at_0063) == [("0064",)]
    assert all("'bingx'" in definition for definition in _exchange_checks(at_0063).values())


def test_downgrade_fails_and_rolls_back_while_a_row_names_bingx(at_0063: str) -> None:
    _alembic(at_0063, "upgrade", "0064")
    _pool(at_0063, _seed_user(at_0063), "bingx")

    with pytest.raises(RuntimeError):
        _alembic(at_0063, "downgrade", "0063")

    assert _version(at_0063) == [("0064",)]
    assert _query(at_0063, "SELECT exchange FROM capital_pools") == [("bingx",)]
