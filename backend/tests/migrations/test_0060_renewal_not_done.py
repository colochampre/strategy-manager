"""Migration ``0060`` -- the renewal not done (paid-plans PP.5d, D24).

* ``ck_billing_entries_kind`` takes ``RENEWAL_NOT_DONE``, and ``ck_billing_entries_amount_sign``
  gives it an amount of exactly zero.
* ``ck_billing_entries_armed_price`` allows the price on that kind too, with a plan, a period
  and a positive price; ``ck_billing_entries_payment_tx`` still keeps a network and a
  transaction on a payment alone.
* The ledger stays append-only.
* Upgrading stores nothing. Downgrading puts the 0057 and 0059 checks back, and refuses while a
  row of the new kind exists, since the old check would orphan it.

Real PostgreSQL, seeded at ``0059``. PostgreSQL's messages are localized, so a refusal is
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
_DB_NAME = "strategy_manager_test_renewal_not_done"
_AT = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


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


def _user(url: str) -> UUID:
    user = uuid4()
    _query(url, "INSERT INTO users (id, email) VALUES (:id, :e)", {"id": user, "e": f"{user}@x.io"})
    return user


def _entry(url: str, user: UUID, **values: Any) -> None:
    row: dict[str, Any] = {
        "id": uuid4(),
        "user_id": user,
        "kind": "RENEWAL_NOT_DONE",
        "amount": 0,
        "balance_after": 4,
        "plan": "PRO",
        "period": "MONTH",
        "armed_price": 10,
        "automatic": True,
        "created_at": _AT,
        **values,
    }
    _query(
        url,
        f"INSERT INTO billing_entries ({', '.join(row)}) "
        f"VALUES ({', '.join(f':{name}' for name in row)})",
        row,
    )


def _refused(constraint: str, call: Any) -> None:
    with pytest.raises(DBAPIError, match=constraint):
        call()


@pytest.fixture
def at_0059() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0059") as url:
        yield url


@pytest.fixture
def at_0060(at_0059: str) -> str:
    result = _alembic(at_0059, "upgrade", "0060")
    assert result.returncode == 0, result.stderr
    return at_0059


def test_upgrade_stores_nothing_and_leaves_existing_rows_unchanged(at_0059: str) -> None:
    user = _user(at_0059)
    _entry(
        at_0059, user, kind="PAYMENT", amount=10, balance_after=10, armed_price=None, plan=None,
        period=None, automatic=False, network="TRON", tx_id="old",
    )  # fmt: skip

    result = _alembic(at_0059, "upgrade", "0060")

    assert result.returncode == 0, result.stderr
    assert _query(at_0059, "SELECT kind, amount FROM billing_entries") == [("PAYMENT", 10)]


def test_the_kind_is_accepted_with_an_amount_of_zero_a_plan_a_period_and_a_price(
    at_0060: str,
) -> None:
    user = _user(at_0060)

    _entry(at_0060, user)

    assert _query(
        at_0060, "SELECT kind, amount, plan, period, armed_price, automatic FROM billing_entries"
    ) == [("RENEWAL_NOT_DONE", 0, "PRO", "MONTH", 10, True)]


@pytest.mark.parametrize("amount", [10, -10])
def test_the_amount_of_a_renewal_not_done_is_exactly_zero(at_0060: str, amount: int) -> None:
    user = _user(at_0060)

    _refused("ck_billing_entries_amount_sign", lambda: _entry(at_0060, user, amount=amount))


@pytest.mark.parametrize(
    "values",
    [{"plan": None}, {"period": None}],
    ids=["no-plan", "no-period"],
)
def test_a_renewal_not_done_names_its_plan_and_period(
    at_0060: str, values: dict[str, Any]
) -> None:
    user = _user(at_0060)

    # The price rule fires first when a plan or period is missing, and the "bought" rule
    # would too: either way the row is refused.
    with pytest.raises(DBAPIError, match="ck_billing_entries_(armed_price|plan_bought)"):
        _entry(at_0060, user, **values)


@pytest.mark.parametrize("price", [0, -1])
def test_its_price_is_positive(at_0060: str, price: int) -> None:
    user = _user(at_0060)

    _refused("ck_billing_entries_armed_price", lambda: _entry(at_0060, user, armed_price=price))


def test_a_purchase_still_keeps_no_armed_price(at_0060: str) -> None:
    user = _user(at_0060)

    _refused(
        "ck_billing_entries_armed_price",
        lambda: _entry(at_0060, user, kind="PURCHASE", amount=-10, balance_after=0),
    )


def test_only_a_payment_keeps_a_network_and_a_transaction(at_0060: str) -> None:
    user = _user(at_0060)

    _refused(
        "ck_billing_entries_payment_tx",
        lambda: _entry(at_0060, user, network="TRON", tx_id="x"),
    )


def test_an_unknown_kind_is_still_refused(at_0060: str) -> None:
    user = _user(at_0060)

    # PostgreSQL reports the first check that fails, and the sign check fails with it.
    _refused(
        "ck_billing_entries_(kind|amount_sign)",
        lambda: _entry(at_0060, user, kind="RENEWAL_DONE"),
    )


def test_the_ledger_stays_append_only(at_0060: str) -> None:
    user = _user(at_0060)
    _entry(at_0060, user)

    with pytest.raises(DBAPIError, match="append-only"):
        _query(at_0060, "UPDATE billing_entries SET balance_after = 5")
    with pytest.raises(DBAPIError, match="append-only"):
        _query(at_0060, "DELETE FROM billing_entries")


def test_downgrade_restores_the_old_checks_when_no_row_of_the_kind_exists(at_0060: str) -> None:
    result = _alembic(at_0060, "downgrade", "0059")

    assert result.returncode == 0, result.stderr
    user = _user(at_0060)
    _refused("ck_billing_entries_(kind|amount_sign)", lambda: _entry(at_0060, user))
    # The armed-price check is the 0059 one again: a purchase's price is still refused, and a
    # payment's still allowed.
    _entry(
        at_0060, user, kind="PAYMENT", amount=10, balance_after=10, automatic=False,
        network="TRON", tx_id="p",
    )  # fmt: skip


def test_downgrade_refuses_while_a_row_of_the_kind_exists(at_0060: str) -> None:
    user = _user(at_0060)
    _entry(at_0060, user)

    result = _alembic(at_0060, "downgrade", "0059")

    assert result.returncode != 0
    assert "RENEWAL_NOT_DONE" in result.stderr
    assert _query(at_0060, "SELECT version_num FROM alembic_version") == [("0060",)]
    assert _query(at_0060, "SELECT count(*) FROM billing_entries") == [(1,)]
