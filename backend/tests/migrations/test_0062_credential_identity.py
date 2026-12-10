"""Migration ``0062`` -- one user per exchange account (account-uniqueness AU.2, S2, S3).

* ``exchange_credentials`` gains ``api_key_fingerprint`` and ``exchange_account_id``,
  both nullable: rows saved before the rule carry neither until the backfill, and
  no row changes.
* Two partial unique indexes, each ``WHERE is_active`` and the column not null,
  refuse a second ACTIVE row with the same value on one exchange.
* NULLs never collide, a deactivated row never collides, and another exchange is
  another account.
* The downgrade drops the indexes and the columns.

Real PostgreSQL, one database per scenario, seeded at ``0061``.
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
_DB_NAME = "strategy_manager_test_credential_identity"
_FINGERPRINT_INDEX = "ux_exchange_credentials_active_key_fingerprint"
_ACCOUNT_INDEX = "ux_exchange_credentials_active_exchange_account"
_COLUMNS = ("api_key_fingerprint", "exchange_account_id")
_FINGERPRINT = "f" * 64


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
    "VALUES (:user_id, :exchange, 'main', :active, '\\x00', '\\x00', '\\x00', '\\x00', "
    "'\\x00', '\\x00', 'wxyz', true, 'UNRECORDED', 'UNRECORDED'{values})"
)


def _credential(
    database_url: str,
    user_id: UUID,
    *,
    exchange: str = "bybit",
    active: bool = True,
    fingerprint: str | None = None,
    account_id: str | None = None,
) -> None:
    """A row saved after the migration. Its two new columns exist only from 0062."""
    _query(
        database_url,
        _INSERT.format(
            columns=", api_key_fingerprint, exchange_account_id",
            values=", :fingerprint, :account_id",
        ),
        {
            "user_id": user_id,
            "exchange": exchange,
            "active": active,
            "fingerprint": fingerprint,
            "account_id": account_id,
        },
    )


def _legacy_credential(database_url: str, user_id: UUID) -> None:
    """A row saved before the migration: it names neither new column."""
    _query(
        database_url,
        _INSERT.format(columns="", values=""),
        {"user_id": user_id, "exchange": "bybit", "active": True},
    )


def _indexes(database_url: str) -> set[str]:
    rows = _query(
        database_url,
        "SELECT indexname FROM pg_indexes WHERE indexname IN (:a, :b)",
        {"a": _FINGERPRINT_INDEX, "b": _ACCOUNT_INDEX},
    )
    return {name for (name,) in rows}


def _columns(database_url: str) -> set[str]:
    rows = _query(
        database_url,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'exchange_credentials' AND column_name = ANY(:names)",
        {"names": list(_COLUMNS)},
    )
    return {name for (name,) in rows}


def _violated(caught: pytest.ExceptionInfo[DBAPIError]) -> str | None:
    return getattr(caught.value.orig.__cause__, "constraint_name", None)  # type: ignore[union-attr]


@pytest.fixture
def at_0061() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0061") as url:
        yield url


def test_upgrade_adds_both_nullable_columns_and_both_indexes_and_changes_no_row(
    at_0061: str,
) -> None:
    _legacy_credential(at_0061, _seed_user(at_0061))
    before = _query(at_0061, "SELECT id, user_id, exchange, is_active FROM exchange_credentials")
    assert _columns(at_0061) == set()

    _alembic(at_0061, "upgrade", "0062")

    assert _columns(at_0061) == set(_COLUMNS)
    assert _indexes(at_0061) == {_FINGERPRINT_INDEX, _ACCOUNT_INDEX}
    assert (
        _query(at_0061, "SELECT id, user_id, exchange, is_active FROM exchange_credentials")
        == before
    )
    assert _query(
        at_0061,
        "SELECT api_key_fingerprint, exchange_account_id FROM exchange_credentials",
    ) == [(None, None)]


def test_two_active_rows_cannot_share_a_fingerprint_on_one_exchange(at_0061: str) -> None:
    first, second = _seed_user(at_0061), _seed_user(at_0061)
    _alembic(at_0061, "upgrade", "0062")
    _credential(at_0061, first, fingerprint=_FINGERPRINT)

    with pytest.raises(DBAPIError) as caught:
        _credential(at_0061, second, fingerprint=_FINGERPRINT)

    assert _violated(caught) == _FINGERPRINT_INDEX


def test_two_active_rows_cannot_share_an_account_id_on_one_exchange(at_0061: str) -> None:
    first, second = _seed_user(at_0061), _seed_user(at_0061)
    _alembic(at_0061, "upgrade", "0062")
    _credential(at_0061, first, fingerprint="1" * 64, account_id="900000001")

    with pytest.raises(DBAPIError) as caught:
        _credential(at_0061, second, fingerprint="2" * 64, account_id="900000001")

    assert _violated(caught) == _ACCOUNT_INDEX


def test_rows_without_a_fingerprint_or_an_account_id_never_collide(at_0061: str) -> None:
    first, second = _seed_user(at_0061), _seed_user(at_0061)
    _alembic(at_0061, "upgrade", "0062")

    _credential(at_0061, first)
    _credential(at_0061, second)
    _credential(at_0061, _seed_user(at_0061), fingerprint="3" * 64)
    _credential(at_0061, _seed_user(at_0061), fingerprint="4" * 64)

    assert _query(at_0061, "SELECT count(*) FROM exchange_credentials") == [(4,)]


def test_a_deactivated_row_never_collides(at_0061: str) -> None:
    first, second = _seed_user(at_0061), _seed_user(at_0061)
    _alembic(at_0061, "upgrade", "0062")
    _credential(at_0061, first, active=False, fingerprint=_FINGERPRINT, account_id="900000001")

    _credential(at_0061, second, fingerprint=_FINGERPRINT, account_id="900000001")

    assert _query(at_0061, "SELECT count(*) FROM exchange_credentials") == [(2,)]


def test_the_same_fingerprint_on_another_exchange_is_another_account(at_0061: str) -> None:
    first, second = _seed_user(at_0061), _seed_user(at_0061)
    _alembic(at_0061, "upgrade", "0062")
    _credential(at_0061, first, exchange="bybit", fingerprint=_FINGERPRINT)

    _credential(at_0061, second, exchange="binance", fingerprint=_FINGERPRINT)

    assert _query(at_0061, "SELECT count(*) FROM exchange_credentials") == [(2,)]


def test_downgrade_drops_the_indexes_and_the_columns_and_the_upgrade_runs_again(
    at_0061: str,
) -> None:
    _alembic(at_0061, "upgrade", "0062")
    _credential(at_0061, _seed_user(at_0061), fingerprint=_FINGERPRINT)

    _alembic(at_0061, "downgrade", "0061")

    assert _indexes(at_0061) == set()
    assert _columns(at_0061) == set()
    assert _query(at_0061, "SELECT count(*) FROM exchange_credentials") == [(1,)]

    _alembic(at_0061, "upgrade", "0062")

    assert _indexes(at_0061) == {_FINGERPRINT_INDEX, _ACCOUNT_INDEX}
