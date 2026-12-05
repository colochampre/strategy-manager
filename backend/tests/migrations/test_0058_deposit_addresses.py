"""Migration ``0058`` -- the deposit addresses (paid-plans PP.5b, S7, D16, D21).

* ``deposit_addresses``: one address per user and network, one index per network, one
  address per network; the network is TRON or BSC; the index is a non-hardened BIP32 index.
* A user's address is never changed or deleted: it can sit in an exchange's list of allowed
  withdrawal addresses.
* Upgrading stores nothing, and downgrading drops the table and its guard cleanly.

Real PostgreSQL, seeded at ``0057``. PostgreSQL's messages are localized, so a refusal is
matched by the constraint's name.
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
_DB_NAME = "strategy_manager_test_deposit_addresses"
_AT = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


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


def _address(url: str, user: UUID, **values: Any) -> None:
    row: dict[str, Any] = {
        "id": uuid4(),
        "user_id": user,
        "network": "TRON",
        "index": 0,
        "address": f"T{uuid4().hex}",
        "created_at": _AT,
        **values,
    }
    columns = ", ".join(f'"{name}"' for name in row)
    _query(
        url,
        f"INSERT INTO deposit_addresses ({columns}) "
        f"VALUES ({', '.join(f':{name}' for name in row)})",
        row,
    )


def _refused(constraint: str, call: Any) -> None:
    with pytest.raises(DBAPIError, match=constraint):
        call()


@pytest.fixture
def at_0057() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0057") as url:
        yield url


@pytest.fixture
def at_0058(at_0057: str) -> str:
    result = _alembic(at_0057, "upgrade", "0058")
    assert result.returncode == 0, result.stderr
    return at_0057


def test_upgrade_adds_the_table_empty(at_0057: str) -> None:
    _seed_user(at_0057, "owner@example.com")

    result = _alembic(at_0057, "upgrade", "0058")

    assert result.returncode == 0, result.stderr
    assert _query(at_0057, "SELECT to_regclass('deposit_addresses') IS NOT NULL") == [(True,)]
    assert _query(at_0057, "SELECT count(*) FROM deposit_addresses") == [(0,)]


def test_a_user_has_one_address_per_network(at_0058: str) -> None:
    user = _seed_user(at_0058, "user@example.com")
    _address(at_0058, user, network="TRON", index=0)

    _refused(
        "uq_deposit_addresses_user_network",
        lambda: _address(at_0058, user, network="TRON", index=1),
    )
    _address(at_0058, user, network="BSC", index=0)


def test_an_index_is_given_once_per_network(at_0058: str) -> None:
    user, other = _seed_user(at_0058, "a@example.com"), _seed_user(at_0058, "b@example.com")
    _address(at_0058, user, network="TRON", index=4)

    _refused(
        "uq_deposit_addresses_network_index",
        lambda: _address(at_0058, other, network="TRON", index=4),
    )
    _address(at_0058, other, network="BSC", index=4)


def test_an_address_belongs_to_one_user_on_a_network(at_0058: str) -> None:
    user, other = _seed_user(at_0058, "a@example.com"), _seed_user(at_0058, "b@example.com")
    _address(at_0058, user, network="TRON", index=0, address="Tsame")

    _refused(
        "uq_deposit_addresses_network_address",
        lambda: _address(at_0058, other, network="TRON", index=1, address="Tsame"),
    )


def test_the_network_is_tron_or_bsc(at_0058: str) -> None:
    user = _seed_user(at_0058, "user@example.com")

    _refused("ck_deposit_addresses_network", lambda: _address(at_0058, user, network="ETH"))


@pytest.mark.parametrize("index", [-1, 2**31, 2**31 + 5])
def test_the_index_is_a_non_hardened_bip32_index(at_0058: str, index: int) -> None:
    user = _seed_user(at_0058, "user@example.com")

    _refused("ck_deposit_addresses_index", lambda: _address(at_0058, user, index=index))


def test_the_last_non_hardened_index_is_accepted(at_0058: str) -> None:
    user = _seed_user(at_0058, "user@example.com")

    _address(at_0058, user, index=2**31 - 1)

    assert _query(at_0058, 'SELECT "index" FROM deposit_addresses') == [(2**31 - 1,)]


def test_an_address_is_never_changed_or_deleted(at_0058: str) -> None:
    user = _seed_user(at_0058, "user@example.com")
    _address(at_0058, user, address="Tkeep")

    with pytest.raises(DBAPIError, match="append-only"):
        _query(at_0058, "UPDATE deposit_addresses SET address = 'Tother'")
    with pytest.raises(DBAPIError, match="append-only"):
        _query(at_0058, "DELETE FROM deposit_addresses")
    assert _query(at_0058, "SELECT address FROM deposit_addresses") == [("Tkeep",)]


def test_downgrade_drops_the_table_and_the_guard(at_0058: str) -> None:
    result = _alembic(at_0058, "downgrade", "0057")

    assert result.returncode == 0, result.stderr
    assert _query(
        at_0058,
        "SELECT to_regclass('deposit_addresses') IS NULL, "
        "NOT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'fn_deposit_addresses_append_only')",
    ) == [(True, True)]
