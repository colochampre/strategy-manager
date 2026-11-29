"""Migration ``0050`` -- the cause ``RECONCILED`` of an execution attempt
(manual-trading MT.5a, S6).

* ``ck_execution_attempts_cause`` takes a fifth cause, ``RECONCILED``: a close the system
  booked by itself, at an estimated price, for a position the venue closed outside it.
* No existing row changes, and the other four causes stay valid.
* The downgrade refuses while any ``RECONCILED`` attempt exists, naming the count: it has a
  ledger row behind it, and the append-only ledger forbids discarding that history.
  Otherwise it restores ``0049``'s constraint exactly.

Real PostgreSQL, one database per scenario, seeded at ``0049``.
"""

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from tests.migrations.test_0038_strategy_sharing import _alembic, _query
from tests.migrations.test_0041_protective_stops import World, _constraint
from tests.pg_head_schema import migrated_database

pytestmark = pytest.mark.integration

_DB_NAME = "strategy_manager_test_reconciled_close_cause"
_CAUSE_CHECK = "ck_execution_attempts_cause"
_OLD_CAUSES = ["SIGNAL", "STOP", "SAFETY_CLOSE", "MANUAL"]
_CONSTRAINT_DEFINITION = (
    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
    "WHERE conname = 'ck_execution_attempts_cause'"
)


@pytest.fixture
def at_0049() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0049") as url:
        yield url


def _close(world: World, allocation: UUID, cause: str) -> UUID:
    attempt = uuid4()
    _query(
        world.url,
        "INSERT INTO execution_attempts (id, user_id, closes_allocation_id, exchange, venue, "
        "settlement_currency, symbol, side, quantity, status, origin, client_order_id, cause) "
        "VALUES (:id, :u, :a, 'bybit', 'usdt-m', 'USDT', 'DOGEUSDT', 'SELL', 76, "
        "'FILLED', 'VENUE', :c, :cause)",
        {
            "id": attempt,
            "u": world.user,
            "a": allocation,
            "c": f"reconciled-{attempt}",
            "cause": cause,
        },
    )
    return attempt


def _causes(url: str) -> dict[UUID, str]:
    return {row[0]: row[1] for row in _query(url, "SELECT id, cause FROM execution_attempts")}


def test_reconciled_is_refused_before_the_migration_and_taken_after(at_0049: str) -> None:
    world = World(at_0049)
    allocation, _ = world.opening()
    with pytest.raises(DBAPIError) as caught:
        _close(world, allocation, "RECONCILED")
    assert _constraint(caught.value) == _CAUSE_CHECK

    _alembic(at_0049, "upgrade", "0050")
    close = _close(world, allocation, "RECONCILED")

    assert _causes(at_0049)[close] == "RECONCILED"


@pytest.mark.parametrize("cause", _OLD_CAUSES)
def test_the_four_older_causes_stay_valid(at_0049: str, cause: str) -> None:
    world = World(at_0049)
    allocation, _ = world.opening()
    _alembic(at_0049, "upgrade", "0050")

    close = _close(world, allocation, cause)

    assert _causes(at_0049)[close] == cause


@pytest.mark.parametrize("cause", ["reconciled", "", "BOT"])
def test_an_unknown_cause_is_still_refused(at_0049: str, cause: str) -> None:
    world = World(at_0049)
    allocation, _ = world.opening()
    _alembic(at_0049, "upgrade", "0050")

    with pytest.raises(DBAPIError) as caught:
        _close(world, allocation, cause)

    assert _constraint(caught.value) == _CAUSE_CHECK


def test_the_upgrade_changes_no_existing_row(at_0049: str) -> None:
    world = World(at_0049)
    allocation, opening = world.opening()
    manual = _close(world, allocation, "MANUAL")
    before = _causes(at_0049)

    _alembic(at_0049, "upgrade", "0050")

    assert _causes(at_0049) == before == {opening: "SIGNAL", manual: "MANUAL"}


def test_downgrade_refuses_while_a_reconciled_attempt_exists(at_0049: str) -> None:
    world = World(at_0049)
    allocation, _ = world.opening()
    _alembic(at_0049, "upgrade", "0050")
    close = _close(world, allocation, "RECONCILED")

    with pytest.raises(RuntimeError, match="RECONCILED"):
        _alembic(at_0049, "downgrade", "0049")

    assert _causes(at_0049)[close] == "RECONCILED"


def test_downgrade_restores_the_constraint_and_the_upgrade_runs_again(at_0049: str) -> None:
    world = World(at_0049)
    allocation, _ = world.opening()
    before = _query(at_0049, _CONSTRAINT_DEFINITION)
    _alembic(at_0049, "upgrade", "0050")

    _alembic(at_0049, "downgrade", "0049")

    assert _query(at_0049, _CONSTRAINT_DEFINITION) == before
    with pytest.raises(DBAPIError) as caught:
        _close(world, allocation, "RECONCILED")
    assert _constraint(caught.value) == _CAUSE_CHECK

    _alembic(at_0049, "upgrade", "0050")
    assert _close(world, allocation, "RECONCILED") in _causes(at_0049)
