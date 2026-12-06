"""Migration ``0059`` -- where each network's deposit scan stopped (paid-plans PP.5c, D22).

* ``deposit_scan_cursors``: one row per network, the last block read; the network is TRON
  or BSC and the block is never negative.
* Upgrading stores nothing, and downgrading drops the table cleanly.
* ``billing_entries.armed_price``: nullable, set only on a payment that has a plan and a
  period, positive; the downgrade drops the column.

Real PostgreSQL, seeded at ``0058``. PostgreSQL's messages are localized, so a refusal is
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
_DB_NAME = "strategy_manager_test_deposit_scan"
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


def _cursor(url: str, **values: Any) -> None:
    row: dict[str, Any] = {"network": "BSC", "last_block": 100, "updated_at": _AT, **values}
    _query(
        url,
        "INSERT INTO deposit_scan_cursors (network, last_block, updated_at) "
        "VALUES (:network, :last_block, :updated_at)",
        row,
    )


def _refused(constraint: str, call: Any) -> None:
    with pytest.raises(DBAPIError, match=constraint):
        call()


@pytest.fixture
def at_0058() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0058") as url:
        yield url


@pytest.fixture
def at_0059(at_0058: str) -> str:
    result = _alembic(at_0058, "upgrade", "0059")
    assert result.returncode == 0, result.stderr
    return at_0058


def test_upgrade_adds_the_table_empty(at_0058: str) -> None:
    result = _alembic(at_0058, "upgrade", "0059")

    assert result.returncode == 0, result.stderr
    assert _query(at_0058, "SELECT to_regclass('deposit_scan_cursors') IS NOT NULL") == [(True,)]
    assert _query(at_0058, "SELECT count(*) FROM deposit_scan_cursors") == [(0,)]


def test_a_network_has_one_cursor(at_0059: str) -> None:
    _cursor(at_0059, network="BSC", last_block=10)

    _refused("pk_deposit_scan_cursors", lambda: _cursor(at_0059, network="BSC", last_block=11))
    _cursor(at_0059, network="TRON", last_block=5)


def test_the_network_is_tron_or_bsc(at_0059: str) -> None:
    _refused("ck_deposit_scan_cursors_network", lambda: _cursor(at_0059, network="ETH"))


@pytest.mark.parametrize("block", [-1, -100])
def test_a_block_is_never_negative(at_0059: str, block: int) -> None:
    _refused("ck_deposit_scan_cursors_block", lambda: _cursor(at_0059, last_block=block))


def test_a_cursor_moves_forward_by_update(at_0059: str) -> None:
    _cursor(at_0059, last_block=10)

    _query(at_0059, "UPDATE deposit_scan_cursors SET last_block = 20 WHERE network = 'BSC'")

    assert _query(at_0059, "SELECT last_block FROM deposit_scan_cursors") == [(20,)]


def _armed_column(url: str) -> list[tuple[Any, ...]]:
    return _query(
        url,
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'billing_entries' AND column_name = 'armed_price'",
    )


def _user(url: str) -> UUID:
    user = uuid4()
    _query(url, "INSERT INTO users (id, email) VALUES (:id, :e)", {"id": user, "e": f"{user}@x.io"})
    return user


def _entry(url: str, user: UUID, **values: Any) -> None:
    row: dict[str, Any] = {
        "id": uuid4(),
        "user_id": user,
        "kind": "PAYMENT",
        "amount": 10,
        "balance_after": 10,
        "created_at": _AT,
        **values,
    }
    _query(
        url,
        f"INSERT INTO billing_entries ({', '.join(row)}) "
        f"VALUES ({', '.join(f':{name}' for name in row)})",
        row,
    )


def test_upgrade_adds_the_nullable_armed_price_and_leaves_old_payments_without_one(
    at_0058: str,
) -> None:
    assert _armed_column(at_0058) == []
    user = _user(at_0058)
    _entry(at_0058, user, plan="PRO", period="MONTH", network="TRON", tx_id="old")

    result = _alembic(at_0058, "upgrade", "0059")

    assert result.returncode == 0, result.stderr
    assert _armed_column(at_0058) == [("YES",)]
    assert _query(at_0058, "SELECT armed_price FROM billing_entries") == [(None,)]


def test_a_payment_with_an_armed_purchase_keeps_its_price(at_0059: str) -> None:
    user = _user(at_0059)
    _entry(at_0059, user, plan="PRO", period="MONTH", armed_price=10, network="TRON", tx_id="a")
    _entry(at_0059, user, network="TRON", tx_id="b")  # nothing armed: no price

    assert _query(at_0059, "SELECT armed_price FROM billing_entries ORDER BY tx_id") == [
        (10,),
        (None,),
    ]


@pytest.mark.parametrize(
    "values",
    [
        {"armed_price": 10, "network": "TRON", "tx_id": "x"},  # no plan and period
        {"armed_price": 10, "plan": "PRO", "network": "TRON", "tx_id": "x"},  # no period
        {"armed_price": 0, "plan": "PRO", "period": "MONTH", "network": "TRON", "tx_id": "x"},
        {"armed_price": -1, "plan": "PRO", "period": "MONTH", "network": "TRON", "tx_id": "x"},
        {
            "kind": "PURCHASE",
            "amount": -10,
            "balance_after": 0,
            "armed_price": 10,
            "plan": "PRO",
            "period": "MONTH",
        },  # not a payment
    ],
    ids=["no-plan", "no-period", "zero", "negative", "not-a-payment"],
)
def test_an_armed_price_is_set_only_on_a_payment_with_a_plan_and_period_and_is_positive(
    at_0059: str, values: dict[str, Any]
) -> None:
    user = _user(at_0059)

    _refused(
        "ck_billing_entries_armed_price", lambda: _entry(at_0059, user, **values)
    )


def test_downgrade_drops_the_table_and_the_column(at_0059: str) -> None:
    result = _alembic(at_0059, "downgrade", "0058")

    assert result.returncode == 0, result.stderr
    assert _query(at_0059, "SELECT to_regclass('deposit_scan_cursors') IS NULL") == [(True,)]
    assert _armed_column(at_0059) == []
