"""Migration ``0051`` -- a strategy's TradingView alert expiry date (manual-trading MT.1,
owner approval L17).

* ``strategies.tv_alert_expires_on`` is a nullable ``DATE``; every existing strategy gets
  none, and no other column changes.
* The downgrade removes the column and leaves every other column as it was.

Real PostgreSQL, one database per scenario, seeded at ``0050``.
"""

from collections.abc import Iterator
from datetime import date
from uuid import UUID

import pytest

from tests.migrations.test_0038_strategy_sharing import _alembic, _query
from tests.migrations.test_0040_strategy_stop_loss_pct import World
from tests.pg_head_schema import migrated_database

pytestmark = pytest.mark.integration

_DB_NAME = "strategy_manager_test_tv_alert_expiry"
_COLUMNS = "id, author_id, name, exchange, venue, fill_mode, enabled, visibility, description"


@pytest.fixture
def at_0050() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0050") as url:
        yield url


def _column(url: str) -> list[tuple[object, ...]]:
    return _query(
        url,
        "SELECT data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'strategies' AND column_name = 'tv_alert_expires_on'",
    )


def _expiry(url: str, strategy: UUID) -> date | None:
    value = _query(
        url, "SELECT tv_alert_expires_on FROM strategies WHERE id = :id", {"id": strategy}
    )[0][0]
    assert value is None or isinstance(value, date)
    return value


def test_the_column_is_a_nullable_date_after_the_upgrade_and_absent_before(
    at_0050: str,
) -> None:
    assert _column(at_0050) == []

    _alembic(at_0050, "upgrade", "0051")

    assert _column(at_0050) == [("date", "YES")]


def test_every_existing_strategy_gets_none_and_nothing_else_changes(at_0050: str) -> None:
    world = World(at_0050)
    first = world.strategy("first")
    second = world.strategy("second")
    before = _query(at_0050, f"SELECT {_COLUMNS} FROM strategies ORDER BY id")

    _alembic(at_0050, "upgrade", "0051")

    assert (_expiry(at_0050, first), _expiry(at_0050, second)) == (None, None)
    assert _query(at_0050, f"SELECT {_COLUMNS} FROM strategies ORDER BY id") == before


def test_a_date_is_stored_and_read_back_as_written(at_0050: str) -> None:
    world = World(at_0050)
    strategy = world.strategy("dated")
    _alembic(at_0050, "upgrade", "0051")

    _query(
        at_0050,
        "UPDATE strategies SET tv_alert_expires_on = '2027-02-28' WHERE id = :id",
        {"id": strategy},
    )

    assert _expiry(at_0050, strategy) == date(2027, 2, 28)


def test_the_downgrade_removes_the_column_and_changes_nothing_else(at_0050: str) -> None:
    world = World(at_0050)
    world.strategy("kept")
    _alembic(at_0050, "upgrade", "0051")
    _query(at_0050, "UPDATE strategies SET tv_alert_expires_on = '2027-02-28'")
    after_upgrade = _query(at_0050, f"SELECT {_COLUMNS} FROM strategies ORDER BY id")

    _alembic(at_0050, "downgrade", "0050")

    assert _column(at_0050) == []
    assert _query(at_0050, f"SELECT {_COLUMNS} FROM strategies ORDER BY id") == after_upgrade
