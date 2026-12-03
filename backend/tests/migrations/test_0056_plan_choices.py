"""Migration ``0056`` -- the choice of what stays active when a plan lapses (paid-plans
PP.4, D9).

* ``plan_choices`` keeps, per user, the plan date the choice was made for and when.
* ``plan_choice_items`` keeps what it keeps: each item names exactly one strategy or one
  subscription, once per user.
* Upgrading changes nothing of a user and stores no choice.
* Deleting a choice, a strategy or a subscription deletes its items.
* Downgrading drops both tables cleanly.

Real PostgreSQL, one database per scenario, seeded at ``0055``. PostgreSQL's messages are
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
_DB_NAME = "strategy_manager_test_plan_choices"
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


def _seed_strategy(url: str, author: UUID) -> UUID:
    strategy = uuid4()
    _query(
        url,
        "INSERT INTO strategies (id, author_id, name, exchange, venue, settlement_currency, "
        "fill_mode, webhook_secret_hash, webhook_secret_last4) VALUES (:id, :u, :name, "
        "'bybit', 'usdt-m', 'USDT', 'PARTIAL', 'fixture-hash', 'fxtr')",
        {"id": strategy, "u": author, "name": f"s-{strategy.hex[:8]}"},
    )
    return strategy


def _seed_subscription(url: str, user: UUID, strategy: UUID) -> UUID:
    pool = _query(
        url,
        "INSERT INTO capital_pools (user_id, exchange, venue, settlement_currency, "
        "min_order_size) VALUES (:u, 'bybit', 'usdt-m', 'USDT', 5) "
        "ON CONFLICT DO NOTHING RETURNING id",
        {"u": user},
    )
    pool_id = (
        pool[0][0]
        if pool
        else _query(url, "SELECT id FROM capital_pools WHERE user_id = :u", {"u": user})[0][0]
    )
    subscription = uuid4()
    _query(
        url,
        "INSERT INTO subscriptions (id, user_id, strategy_id, pool_id, allocation_percent, "
        "status) VALUES (:id, :u, :s, :p, 20, 'ACTIVE')",
        {"id": subscription, "u": user, "s": strategy, "p": pool_id},
    )
    return subscription


def _choice(url: str, user_id: UUID) -> None:
    _query(
        url,
        "INSERT INTO plan_choices (user_id, plan_until, chosen_at) VALUES (:u, :until, :at)",
        {"u": user_id, "until": _AT, "at": _AT},
    )


def _item(
    url: str, user_id: UUID, *, strategy: UUID | None = None, subscription: UUID | None = None
) -> None:
    _query(
        url,
        "INSERT INTO plan_choice_items (id, user_id, strategy_id, subscription_id) "
        "VALUES (:id, :u, :s, :sub)",
        {"id": uuid4(), "u": user_id, "s": strategy, "sub": subscription},
    )


def _count(url: str, table: str) -> int:
    return int(_query(url, f"SELECT count(*) FROM {table}")[0][0])


@pytest.fixture
def at_0055() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0055") as url:
        yield url


@pytest.fixture
def at_0056(at_0055: str) -> str:
    result = _alembic(at_0055, "upgrade", "0056")
    assert result.returncode == 0, result.stderr
    return at_0055


def test_upgrade_adds_the_two_tables_empty_and_changes_no_user(at_0055: str) -> None:
    _seed_user(at_0055, "owner@example.com")
    before = _query(at_0055, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email")

    result = _alembic(at_0055, "upgrade", "0056")

    assert result.returncode == 0, result.stderr
    assert _query(
        at_0055,
        "SELECT to_regclass('plan_choices') IS NOT NULL, "
        "to_regclass('plan_choice_items') IS NOT NULL",
    ) == [(True, True)]
    assert _count(at_0055, "plan_choices") == 0
    assert _count(at_0055, "plan_choice_items") == 0
    assert _query(at_0055, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email") == before


def test_a_choice_keeps_strategies_and_subscriptions(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    author = _seed_user(at_0056, "author@example.com")
    own = _seed_strategy(at_0056, user)
    other = _seed_strategy(at_0056, author)
    subscription = _seed_subscription(at_0056, user, other)

    _choice(at_0056, user)
    _item(at_0056, user, strategy=own)
    _item(at_0056, user, subscription=subscription)

    assert _query(
        at_0056,
        "SELECT strategy_id IS NOT NULL, subscription_id IS NOT NULL "
        "FROM plan_choice_items ORDER BY strategy_id IS NULL",
    ) == [(True, False), (False, True)]


def test_an_item_is_kept_unless_it_says_it_was_left_out(at_0056: str) -> None:
    # D11: the items left out are stored too, so the rule can tell them from what was not
    # active when the choice was saved.
    user = _seed_user(at_0056, "user@example.com")
    kept, left_out = _seed_strategy(at_0056, user), _seed_strategy(at_0056, user)
    _choice(at_0056, user)
    _item(at_0056, user, strategy=kept)
    _query(
        at_0056,
        "INSERT INTO plan_choice_items (id, user_id, strategy_id, kept) "
        "VALUES (:id, :u, :s, false)",
        {"id": uuid4(), "u": user, "s": left_out},
    )

    assert set(_query(at_0056, "SELECT strategy_id, kept FROM plan_choice_items")) == {
        (kept, True),
        (left_out, False),
    }
    with pytest.raises(DBAPIError, match="kept"):
        _query(
            at_0056,
            "INSERT INTO plan_choice_items (id, user_id, strategy_id, kept) "
            "VALUES (:id, :u, :s, NULL)",
            {"id": uuid4(), "u": user, "s": _seed_strategy(at_0056, user)},
        )


def test_a_user_has_one_choice(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    _choice(at_0056, user)

    with pytest.raises(DBAPIError, match="pk_plan_choices"):
        _choice(at_0056, user)


def test_a_choice_for_a_user_that_does_not_exist_is_refused(at_0056: str) -> None:
    with pytest.raises(DBAPIError, match="fk_plan_choices_user"):
        _choice(at_0056, uuid4())


def test_an_item_of_a_choice_that_does_not_exist_is_refused(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    strategy = _seed_strategy(at_0056, user)

    with pytest.raises(DBAPIError, match="fk_plan_choice_items_choice"):
        _item(at_0056, user, strategy=strategy)


def test_an_item_names_exactly_one_target(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    strategy = _seed_strategy(at_0056, user)
    subscription = _seed_subscription(at_0056, user, strategy)
    _choice(at_0056, user)

    with pytest.raises(DBAPIError, match="ck_plan_choice_items_one_target"):
        _item(at_0056, user)
    with pytest.raises(DBAPIError, match="ck_plan_choice_items_one_target"):
        _item(at_0056, user, strategy=strategy, subscription=subscription)


def test_an_item_names_a_strategy_or_subscription_that_exists(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    _choice(at_0056, user)

    with pytest.raises(DBAPIError, match="fk_plan_choice_items_strategy"):
        _item(at_0056, user, strategy=uuid4())
    with pytest.raises(DBAPIError, match="fk_plan_choice_items_subscription"):
        _item(at_0056, user, subscription=uuid4())


def test_a_target_is_kept_once_per_user(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    strategy = _seed_strategy(at_0056, user)
    subscription = _seed_subscription(at_0056, user, strategy)
    _choice(at_0056, user)
    _item(at_0056, user, strategy=strategy)
    _item(at_0056, user, subscription=subscription)

    with pytest.raises(DBAPIError, match="uq_plan_choice_items_strategy"):
        _item(at_0056, user, strategy=strategy)
    with pytest.raises(DBAPIError, match="uq_plan_choice_items_subscription"):
        _item(at_0056, user, subscription=subscription)


def test_deleting_a_choice_deletes_its_items(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    strategy = _seed_strategy(at_0056, user)
    _choice(at_0056, user)
    _item(at_0056, user, strategy=strategy)

    _query(at_0056, "DELETE FROM plan_choices WHERE user_id = :u", {"u": user})

    assert _count(at_0056, "plan_choice_items") == 0
    assert _count(at_0056, "strategies") == 1


def test_deleting_a_subscription_deletes_the_item_naming_it(at_0056: str) -> None:
    user = _seed_user(at_0056, "user@example.com")
    strategy = _seed_strategy(at_0056, user)
    subscription = _seed_subscription(at_0056, user, strategy)
    _choice(at_0056, user)
    _item(at_0056, user, subscription=subscription)

    _query(at_0056, "DELETE FROM subscriptions WHERE id = :id", {"id": subscription})

    assert _count(at_0056, "plan_choice_items") == 0
    assert _count(at_0056, "plan_choices") == 1


def test_downgrade_drops_both_tables_and_keeps_the_users(at_0056: str) -> None:
    user = _seed_user(at_0056, "owner@example.com")
    strategy = _seed_strategy(at_0056, user)
    _choice(at_0056, user)
    _item(at_0056, user, strategy=strategy)
    before = _query(at_0056, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email")

    result = _alembic(at_0056, "downgrade", "0055")

    assert result.returncode == 0, result.stderr
    assert _query(
        at_0056,
        "SELECT to_regclass('plan_choices') IS NULL, to_regclass('plan_choice_items') IS NULL",
    ) == [(True, True)]
    assert _query(at_0056, f"SELECT {_USER_COLUMNS} FROM users ORDER BY email") == before
    assert _count(at_0056, "strategies") == 1
