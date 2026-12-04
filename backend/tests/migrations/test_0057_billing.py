"""Migration ``0057`` -- the balance, its ledger and the renewal settings (paid-plans PP.5a,
D14-D16, D20).

* ``billing_accounts``: one row per user; the balance never goes below zero; the renewal
  is off by default with a month as its period; an armed purchase names its plan and its
  period together.
* ``billing_entries``: the ledger. A payment adds, a purchase subtracts, a move up
  subtracts nothing; the balance after never goes below zero; a network and a transaction
  come together, only on a payment, and a transaction is recorded once.
* The ledger is append-only: a row cannot be updated or deleted.
* Upgrading stores nothing, and downgrading drops both tables cleanly.

Real PostgreSQL, seeded at ``0056``. PostgreSQL's messages are localized, so a refusal is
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
_DB_NAME = "strategy_manager_test_billing"
_AT = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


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


def _account(url: str, user: UUID, **values: Any) -> None:
    columns = ["user_id", *values]
    marks = [":user_id", *(f":{name}" for name in values)]
    _query(
        url,
        f"INSERT INTO billing_accounts ({', '.join(columns)}) VALUES ({', '.join(marks)})",
        {"user_id": user, **values},
    )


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


def _refused(url: str, constraint: str, call: Any) -> None:
    with pytest.raises(DBAPIError, match=constraint):
        call()
    del url


@pytest.fixture
def at_0056() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0056") as url:
        yield url


@pytest.fixture
def at_0057(at_0056: str) -> str:
    result = _alembic(at_0056, "upgrade", "0057")
    assert result.returncode == 0, result.stderr
    return at_0056


def test_upgrade_adds_the_two_tables_empty(at_0056: str) -> None:
    _seed_user(at_0056, "owner@example.com")

    result = _alembic(at_0056, "upgrade", "0057")

    assert result.returncode == 0, result.stderr
    assert _query(
        at_0056,
        "SELECT to_regclass('billing_accounts') IS NOT NULL, "
        "to_regclass('billing_entries') IS NOT NULL",
    ) == [(True, True)]
    assert _query(at_0056, "SELECT count(*) FROM billing_accounts") == [(0,)]
    assert _query(at_0056, "SELECT count(*) FROM billing_entries") == [(0,)]


def test_a_new_account_has_no_balance_no_renewal_and_a_month_as_its_period(at_0057: str) -> None:
    user = _seed_user(at_0057, "user@example.com")

    _account(at_0057, user)

    assert _query(
        at_0057,
        "SELECT balance, auto_renew, renewal_period, renewal_plan, armed_plan, armed_period "
        "FROM billing_accounts",
    ) == [(0, False, "MONTH", None, None, None)]


def test_the_balance_never_goes_below_zero(at_0057: str) -> None:
    user = _seed_user(at_0057, "user@example.com")

    _refused(
        at_0057,
        "ck_billing_accounts_balance",
        lambda: _account(at_0057, user, balance=-1),
    )


def test_the_renewal_period_and_plan_are_closed_sets(at_0057: str) -> None:
    user, other = _seed_user(at_0057, "a@example.com"), _seed_user(at_0057, "b@example.com")

    _refused(
        at_0057,
        "ck_billing_accounts_renewal_period",
        lambda: _account(at_0057, user, renewal_period="WEEK"),
    )
    _refused(
        at_0057,
        "ck_billing_accounts_renewal_plan",
        lambda: _account(at_0057, other, renewal_plan="FREE"),
    )
    _account(at_0057, other, renewal_plan="PRO", renewal_period="YEAR")


def test_an_armed_purchase_names_its_plan_and_its_period_together(at_0057: str) -> None:
    user, other, third = (_seed_user(at_0057, f"{n}@example.com") for n in "abc")

    _refused(
        at_0057,
        "ck_billing_accounts_armed_together",
        lambda: _account(at_0057, user, armed_plan="PRO"),
    )
    _refused(
        at_0057,
        "ck_billing_accounts_armed_together",
        lambda: _account(at_0057, other, armed_period="MONTH"),
    )
    _refused(
        at_0057,
        "ck_billing_accounts_armed_plan",
        lambda: _account(at_0057, third, armed_plan="FREE", armed_period="MONTH"),
    )
    _account(at_0057, third, armed_plan="PREMIUM", armed_period="YEAR")


def test_deleting_a_user_deletes_the_account(at_0057: str) -> None:
    user = _seed_user(at_0057, "user@example.com")
    _account(at_0057, user)

    _query(at_0057, "DELETE FROM users WHERE id = :u", {"u": user})

    assert _query(at_0057, "SELECT count(*) FROM billing_accounts") == [(0,)]


def test_a_payment_adds_a_purchase_subtracts_and_a_move_up_subtracts_nothing(
    at_0057: str,
) -> None:
    user = _seed_user(at_0057, "user@example.com")

    _entry(at_0057, user, kind="PAYMENT", amount=10, network="TRON", tx_id="a")
    _entry(at_0057, user, kind="PURCHASE", amount=-10, balance_after=0, plan="PRO", period="MONTH")
    _entry(at_0057, user, kind="MOVE_UP", amount=0, balance_after=0, plan="PREMIUM", period="MONTH")

    assert _query(at_0057, "SELECT kind, amount FROM billing_entries ORDER BY seq") == [
        ("PAYMENT", 10),
        ("PURCHASE", -10),
        ("MOVE_UP", 0),
    ]


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"kind": "PAYMENT", "amount": -5, "network": "TRON", "tx_id": "x"}, "amount_sign"),
        ({"kind": "PAYMENT", "amount": 0, "network": "TRON", "tx_id": "x"}, "amount_sign"),
        (
            {"kind": "PURCHASE", "amount": 5, "plan": "PRO", "period": "MONTH"},
            "amount_sign",
        ),
        (
            {"kind": "PURCHASE", "amount": 0, "plan": "PRO", "period": "MONTH"},
            "amount_sign",
        ),
        (
            {"kind": "MOVE_UP", "amount": -1, "plan": "PREMIUM", "period": "MONTH"},
            "amount_sign",
        ),
        ({"kind": "REFUND", "amount": 1}, "(amount_sign|kind)"),
        ({"balance_after": -1}, "balance_after"),
    ],
)
def test_a_ledger_row_with_the_wrong_sign_or_kind_is_refused(
    at_0057: str, values: dict[str, Any], constraint: str
) -> None:
    user = _seed_user(at_0057, "user@example.com")

    _refused(
        at_0057,
        f"ck_billing_entries_{constraint}",
        lambda: _entry(at_0057, user, **values),
    )


def test_a_purchase_names_its_plan_and_period(at_0057: str) -> None:
    user = _seed_user(at_0057, "user@example.com")

    _refused(
        at_0057,
        "ck_billing_entries_plan_bought",
        lambda: _entry(at_0057, user, kind="PURCHASE", amount=-10, balance_after=0),
    )


def test_a_network_and_a_transaction_come_together_and_only_on_a_payment(at_0057: str) -> None:
    user = _seed_user(at_0057, "user@example.com")

    _refused(
        at_0057,
        "ck_billing_entries_payment_tx",
        lambda: _entry(at_0057, user, network="TRON"),
    )
    _refused(
        at_0057,
        "ck_billing_entries_payment_tx",
        lambda: _entry(at_0057, user, tx_id="a"),
    )
    _refused(
        at_0057,
        "ck_billing_entries_payment_tx",
        lambda: _entry(
            at_0057,
            user,
            kind="PURCHASE",
            amount=-10,
            balance_after=0,
            plan="PRO",
            period="MONTH",
            network="TRON",
            tx_id="a",
        ),
    )


def test_a_transaction_is_recorded_once_per_network(at_0057: str) -> None:
    user, other = _seed_user(at_0057, "a@example.com"), _seed_user(at_0057, "b@example.com")
    _entry(at_0057, user, network="TRON", tx_id="abc")

    _refused(
        at_0057,
        "uq_billing_entries_network_tx",
        lambda: _entry(at_0057, other, network="TRON", tx_id="abc"),
    )
    _entry(at_0057, other, network="BSC", tx_id="abc")


def test_the_ledger_is_append_only(at_0057: str) -> None:
    user = _seed_user(at_0057, "user@example.com")
    _entry(at_0057, user, network="TRON", tx_id="abc")

    with pytest.raises(DBAPIError, match="append-only"):
        _query(at_0057, "UPDATE billing_entries SET amount = 99")
    with pytest.raises(DBAPIError, match="append-only"):
        _query(at_0057, "DELETE FROM billing_entries")
    assert _query(at_0057, "SELECT amount FROM billing_entries") == [(10,)]


def test_downgrade_drops_both_tables_and_the_guard(at_0057: str) -> None:
    result = _alembic(at_0057, "downgrade", "0056")

    assert result.returncode == 0, result.stderr
    assert _query(
        at_0057,
        "SELECT to_regclass('billing_accounts') IS NULL, to_regclass('billing_entries') IS NULL, "
        "NOT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'fn_billing_entries_append_only')",
    ) == [(True, True, True)]
