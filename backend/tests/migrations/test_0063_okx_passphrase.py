"""Migration ``0063`` -- OKX in the schema, with its passphrase (okx OKX.2).

* ``exchange_credentials`` gains ``api_passphrase_ciphertext`` and
  ``api_passphrase_nonce``, both nullable, and no existing row changes.
* Two CHECKs: the two halves are set together, and a passphrase is present
  exactly on an ``okx`` row.
* Every ``ck_<table>_exchange`` CHECK accepts ``okx``.
* The downgrade removes all of it, and refuses while an OKX key is stored: the
  passphrase it would drop cannot be written again.

Real PostgreSQL, one database per scenario, seeded at ``0062``.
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
_DB_NAME = "strategy_manager_test_okx_passphrase"
_COLUMNS = ("api_passphrase_ciphertext", "api_passphrase_nonce")
_CHECKS = (
    "ck_exchange_credentials_passphrase_only_okx",
    "ck_exchange_credentials_passphrase_sealed_together",
)
_EXCHANGE_TABLES = (
    "capital_pools",
    "execution_attempts",
    "ledger_entries",
    "pool_balance_snapshots",
    "reconciliation_discrepancies",
    "reservations",
    "strategies",
)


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


_INSERT = (
    "INSERT INTO exchange_credentials (user_id, exchange, label, is_active, wrapped_dek, "
    "dek_nonce, api_key_ciphertext, api_key_nonce, api_secret_ciphertext, api_secret_nonce, "
    "api_key_last4, trade_capable, trade_capability_source, withdraw_check{columns}) "
    "VALUES (:user_id, :exchange, 'main', true, '\\x00', '\\x00', '\\x00', '\\x00', "
    "'\\x00', '\\x00', 'wxyz', true, 'UNRECORDED', 'UNRECORDED'{values})"
)


def _legacy_credential(database_url: str, user_id: UUID) -> None:
    """A row saved before the migration: it names neither new column."""
    _query(
        database_url,
        _INSERT.format(columns="", values=""),
        {"user_id": user_id, "exchange": "bybit"},
    )


def _credential(
    database_url: str, user_id: UUID, *, exchange: str, passphrase: bytes | None
) -> None:
    _query(
        database_url,
        _INSERT.format(
            columns=", api_passphrase_ciphertext, api_passphrase_nonce",
            values=", :passphrase, :passphrase",
        ),
        {"user_id": user_id, "exchange": exchange, "passphrase": passphrase},
    )


def _columns(database_url: str) -> set[str]:
    rows = _query(
        database_url,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'exchange_credentials' AND column_name = ANY(:names)",
        {"names": list(_COLUMNS)},
    )
    return {name for (name,) in rows}


def _checks(database_url: str) -> set[str]:
    rows = _query(
        database_url,
        "SELECT conname FROM pg_constraint WHERE conname = ANY(:names)",
        {"names": list(_CHECKS)},
    )
    return {name for (name,) in rows}


def _exchange_checks(database_url: str) -> dict[str, str]:
    """Each ``ck_<table>_exchange`` CHECK's table and definition."""
    rows = _query(
        database_url,
        "SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE contype = 'c' AND conname = 'ck_' || conrelid::regclass::text || '_exchange'",
    )
    return {table: definition for table, definition in rows}


def _violated(caught: pytest.ExceptionInfo[DBAPIError]) -> str | None:
    return getattr(caught.value.orig.__cause__, "constraint_name", None)  # type: ignore[union-attr]


@pytest.fixture
def at_0062() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0062") as url:
        yield url


def test_upgrade_adds_both_nullable_columns_and_both_checks_and_changes_no_row(
    at_0062: str,
) -> None:
    _legacy_credential(at_0062, _seed_user(at_0062))
    before = _query(at_0062, "SELECT id, user_id, exchange, is_active FROM exchange_credentials")
    assert _columns(at_0062) == set()

    _alembic(at_0062, "upgrade", "0063")

    assert _columns(at_0062) == set(_COLUMNS)
    assert _checks(at_0062) == set(_CHECKS)
    assert (
        _query(at_0062, "SELECT id, user_id, exchange, is_active FROM exchange_credentials")
        == before
    )
    assert _query(
        at_0062,
        "SELECT api_passphrase_ciphertext, api_passphrase_nonce FROM exchange_credentials",
    ) == [(None, None)]


def test_every_exchange_check_accepts_okx(at_0062: str) -> None:
    assert set(_exchange_checks(at_0062)) == set(_EXCHANGE_TABLES)
    assert not any("okx" in definition for definition in _exchange_checks(at_0062).values())

    _alembic(at_0062, "upgrade", "0063")

    checks = _exchange_checks(at_0062)
    assert set(checks) == set(_EXCHANGE_TABLES)
    for table, definition in checks.items():
        assert "'okx'" in definition, table
        for kept in ("'pionex'", "'bybit'", "'binance'"):
            assert kept in definition, (table, kept)


def test_an_okx_key_is_stored_only_with_its_passphrase(at_0062: str) -> None:
    _alembic(at_0062, "upgrade", "0063")
    _credential(at_0062, _seed_user(at_0062), exchange="okx", passphrase=b"\x01")

    with pytest.raises(DBAPIError) as caught:
        _credential(at_0062, _seed_user(at_0062), exchange="okx", passphrase=None)

    assert _violated(caught) == "ck_exchange_credentials_passphrase_only_okx"
    assert _query(at_0062, "SELECT count(*) FROM exchange_credentials") == [(1,)]


def test_no_other_exchange_stores_a_passphrase(at_0062: str) -> None:
    _alembic(at_0062, "upgrade", "0063")

    with pytest.raises(DBAPIError) as caught:
        _credential(at_0062, _seed_user(at_0062), exchange="bybit", passphrase=b"\x01")

    assert _violated(caught) == "ck_exchange_credentials_passphrase_only_okx"


def test_downgrade_removes_everything_and_the_upgrade_runs_again(at_0062: str) -> None:
    _alembic(at_0062, "upgrade", "0063")
    _credential(at_0062, _seed_user(at_0062), exchange="bybit", passphrase=None)

    _alembic(at_0062, "downgrade", "0062")

    assert _columns(at_0062) == set()
    assert _checks(at_0062) == set()
    assert not any("okx" in definition for definition in _exchange_checks(at_0062).values())
    assert set(_exchange_checks(at_0062)) == set(_EXCHANGE_TABLES)
    assert _query(at_0062, "SELECT count(*) FROM exchange_credentials") == [(1,)]

    _alembic(at_0062, "upgrade", "0063")

    assert _columns(at_0062) == set(_COLUMNS)


def test_downgrade_refuses_while_an_okx_key_is_stored_and_changes_nothing(
    at_0062: str,
) -> None:
    _alembic(at_0062, "upgrade", "0063")
    _credential(at_0062, _seed_user(at_0062), exchange="okx", passphrase=b"\x01")

    with pytest.raises(RuntimeError, match="OKX"):
        _alembic(at_0062, "downgrade", "0062")

    assert _columns(at_0062) == set(_COLUMNS)
    assert _checks(at_0062) == set(_CHECKS)
    assert _query(at_0062, "SELECT version_num FROM alembic_version") == [("0063",)]
