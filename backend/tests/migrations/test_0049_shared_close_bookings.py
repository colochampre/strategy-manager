"""Migration ``0049`` -- the booking of a close shared by several allocations
(manual-trading MT.3, S4).

* ``booking_proposal_shares`` holds, for a proposal that closes SEVERAL allocations, the part
  of each frozen fill that closes each one: proposal, allocation, strategy, fill, quantity, fee.
  One fill is shared to one allocation at most once; the quantity is positive and the fee is
  not negative; the proposal, the allocation and the strategy must exist; deleting the proposal
  takes its shares.
* ``ck_booking_proposals_single_allocation`` becomes ``ck_booking_proposals_allocation_observed``:
  the proposal's allocation is one of the observed ones, and there is at least one. Several are
  allowed now; that the shares name exactly the observed allocations is the application's rule.
* ``ux_ledger_exchange_fill`` is unique per ALLOCATION as well: one venue fill is booked as one
  row per allocation it closed, never twice for the same one.
* No existing row changes.
* The downgrade refuses while a shared proposal exists or a fill id is recorded under two
  allocations, instead of losing or rejecting them; otherwise it restores ``0048`` exactly.

Real PostgreSQL, one database per scenario, seeded at ``0048``.
"""

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from tests.migrations.test_0038_strategy_sharing import _alembic, _has_table, _query
from tests.migrations.test_0041_protective_stops import World, _constraint
from tests.pg_head_schema import migrated_database

pytestmark = pytest.mark.integration

_DB_NAME = "strategy_manager_test_shared_close_bookings"
_TABLE = "booking_proposal_shares"
_OLD_CHECK = "ck_booking_proposals_single_allocation"
_NEW_CHECK = "ck_booking_proposals_allocation_observed"
_LEDGER_UNIQUE = "ux_ledger_exchange_fill"
_QUANTITY_CHECK = "ck_booking_proposal_shares_quantity_positive"
_FEE_CHECK = "ck_booking_proposal_shares_fee_not_negative"
_PROPOSAL_FK = "fk_booking_proposal_shares_proposal"
_ALLOCATION_FK = "fk_booking_proposal_shares_allocation"
_STRATEGY_FK = "fk_booking_proposal_shares_strategy"
_PRIMARY_KEY = "booking_proposal_shares_pkey"
_LEDGER_UNIQUE_DEFINITION = (
    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ux_ledger_exchange_fill'"
)


@pytest.fixture
def at_0048() -> Iterator[str]:
    with migrated_database(_DB_NAME, "0048") as url:
        yield url


class Book:
    """A user's pool at ``0048`` with the rows a close touches: allocations with their
    opening attempts, a discrepancy, proposals and ledger rows."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.world = World(url)
        self.user = self.world.user
        self.strategy = self.world.strategy
        self.pool = self.world.pool

    def allocation(self) -> tuple[UUID, UUID]:
        """``(allocation, attempt)``: a reservation and the opening attempt that spent it."""
        return self.world.opening()

    def discrepancy(self, symbol: str = "SOLUSDT") -> UUID:
        discrepancy = uuid4()
        _query(
            self.url,
            "INSERT INTO reconciliation_discrepancies (id, user_id, pool_id, exchange, venue, "
            "settlement_currency, symbol, kind, venue_net_base, ledger_net_base, first_scan_id, "
            "last_scan_id) VALUES (:id, :u, :p, 'bybit', 'usdt-m', 'USDT', :sym, "
            "'ATTRIBUTABLE_FULL_CLOSE', 0, 1.5, gen_random_uuid(), gen_random_uuid())",
            {"id": discrepancy, "u": self.user, "p": self.pool, "sym": symbol},
        )
        return discrepancy

    def proposal(
        self,
        discrepancy: UUID,
        allocation: UUID,
        observed: list[UUID],
        *,
        state: str = "PENDING",
    ) -> UUID:
        proposal = uuid4()
        decided = ", decided_at, execution_attempt_id" if state == "APPROVED" else ""
        decided_values = ", now(), NULL" if state == "APPROVED" else ""
        _query(
            self.url,
            "INSERT INTO booking_proposals (id, user_id, pool_id, discrepancy_id, exchange, "
            "venue, settlement_currency, symbol, kind, allocation_id, strategy_id, side, "
            "quantity, observed_venue_net_base, observed_ledger_net_base, "
            "observed_allocation_ids, fills, client_order_id, expires_at, prepared_by_job_id, "
            f"state{decided}) VALUES (:id, :u, :p, :d, 'bybit', 'usdt-m', 'USDT', 'SOLUSDT', "
            "'ATTRIBUTABLE_FULL_CLOSE', :a, :s, 'SELL', 1.5, 0, 1.5, "
            "CAST(:observed AS uuid[]), '[{}]', :c, now() + interval '1 hour', "
            f"gen_random_uuid(), :state{decided_values})",
            {
                "id": proposal,
                "u": self.user,
                "p": self.pool,
                "d": discrepancy,
                "a": allocation,
                "s": self.strategy,
                "observed": list(observed),
                "c": f"vnu:bybit:fill:{uuid4()}",
                "state": state,
            },
        )
        return proposal

    def share(
        self,
        proposal: UUID,
        allocation: UUID,
        *,
        fill: str = "F1",
        quantity: str = "0.5",
        fee: str = "0.01",
        strategy: UUID | None = None,
    ) -> None:
        _query(
            self.url,
            "INSERT INTO booking_proposal_shares (proposal_id, allocation_id, strategy_id, "
            "exchange_fill_id, quantity, fee) VALUES (:p, :a, :s, :f, :q, :fee)",
            {
                "p": proposal,
                "a": allocation,
                "s": strategy or self.strategy,
                "f": fill,
                "q": Decimal(quantity),
                "fee": Decimal(fee),
            },
        )

    def ledger_row(
        self, allocation: UUID, attempt: UUID, *, fill: str, user: UUID | None = None
    ) -> None:
        _query(
            self.url,
            "INSERT INTO ledger_entries (user_id, strategy_id, allocation_id, "
            "execution_attempt_id, exchange, venue, settlement_currency, symbol, side, "
            "quantity, price, fee_currency, notional, exchange_order_id, exchange_fill_id, "
            "filled_at, usd_rate_at_fill) VALUES (:u, :s, :a, :t, 'bybit', 'usdt-m', 'USDT', "
            "'SOLUSDT', 'SELL', 0.5, 20, 'USDT', 10, 'o-1', :f, now(), 1)",
            {
                "u": user or self.user,
                "s": self.strategy,
                "a": allocation,
                "t": attempt,
                "f": fill,
            },
        )


def _snapshot(url: str) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: _query(url, f"SELECT to_jsonb(t)::text FROM {table} t ORDER BY 1")  # noqa: S608
        for table in ("booking_proposals", "ledger_entries", "reconciliation_discrepancies")
    }


def test_a_share_is_a_row_naming_its_proposal_allocation_strategy_and_fill(at_0048: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    discrepancy = book.discrepancy()
    assert not _has_table(at_0048, _TABLE)
    _alembic(at_0048, "upgrade", "0049")
    proposal = book.proposal(discrepancy, first, [first, second])

    book.share(proposal, first, fill="F1", quantity="0.4", fee="0.001")
    book.share(proposal, second, fill="F1", quantity="0.6", fee="0.002")

    assert _query(
        at_0048,
        "SELECT allocation_id = :a, exchange_fill_id, quantity, fee FROM booking_proposal_shares "
        "ORDER BY quantity",
        {"a": first},
    ) == [
        (True, "F1", Decimal("0.4"), Decimal("0.001")),
        (False, "F1", Decimal("0.6"), Decimal("0.002")),
    ]


def test_one_fill_is_shared_to_one_allocation_at_most_once(at_0048: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    proposal = book.proposal(book.discrepancy(), first, [first, second])
    book.share(proposal, first, fill="F1")

    with pytest.raises(DBAPIError) as caught:
        book.share(proposal, first, fill="F1")

    assert _constraint(caught.value) == _PRIMARY_KEY
    book.share(proposal, first, fill="F2")
    book.share(proposal, second, fill="F1")
    assert _query(at_0048, "SELECT count(*) FROM booking_proposal_shares") == [(3,)]


@pytest.mark.parametrize("quantity", ["0", "-0.1"])
def test_a_share_has_a_positive_quantity(at_0048: str, quantity: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    proposal = book.proposal(book.discrepancy(), first, [first, second])

    with pytest.raises(DBAPIError) as caught:
        book.share(proposal, first, quantity=quantity)

    assert _constraint(caught.value) == _QUANTITY_CHECK


def test_a_share_has_a_fee_that_is_not_negative_and_may_be_zero(at_0048: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    proposal = book.proposal(book.discrepancy(), first, [first, second])

    with pytest.raises(DBAPIError) as caught:
        book.share(proposal, first, fee="-0.0001")
    assert _constraint(caught.value) == _FEE_CHECK

    book.share(proposal, first, fee="0")
    assert _query(at_0048, "SELECT fee FROM booking_proposal_shares") == [(Decimal("0"),)]


def test_a_share_names_a_proposal_an_allocation_and_a_strategy_that_exist(at_0048: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    proposal = book.proposal(book.discrepancy(), first, [first, second])

    for kwargs, subject, constraint in (
        ({}, uuid4(), _PROPOSAL_FK),
        ({"allocation": uuid4()}, proposal, _ALLOCATION_FK),
        ({"strategy": uuid4()}, proposal, _STRATEGY_FK),
    ):
        with pytest.raises(DBAPIError) as caught:
            book.share(
                subject,
                kwargs.get("allocation", first),  # type: ignore[arg-type]
                strategy=kwargs.get("strategy"),  # type: ignore[arg-type]
            )
        assert _constraint(caught.value) == constraint
    assert _query(at_0048, "SELECT count(*) FROM booking_proposal_shares") == [(0,)]


def test_deleting_a_proposal_takes_its_shares_with_it(at_0048: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    kept = book.proposal(book.discrepancy("AAAUSDT"), first, [first, second])
    gone = book.proposal(book.discrepancy("BBBUSDT"), first, [first, second])
    book.share(kept, first)
    book.share(gone, first)
    book.share(gone, second)

    _query(at_0048, "DELETE FROM booking_proposals WHERE id = :p", {"p": gone})

    assert _query(at_0048, "SELECT proposal_id FROM booking_proposal_shares") == [(kept,)]


def test_a_proposal_may_observe_several_allocations_after_the_migration_only(
    at_0048: str,
) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    discrepancy = book.discrepancy()
    with pytest.raises(DBAPIError) as before:
        book.proposal(discrepancy, first, [first, second])
    assert _constraint(before.value) == _OLD_CHECK

    _alembic(at_0048, "upgrade", "0049")
    book.proposal(discrepancy, first, [first, second])

    observed = _query(at_0048, "SELECT cardinality(observed_allocation_ids) FROM booking_proposals")
    assert observed == [(2,)]


def test_the_proposals_allocation_must_be_one_of_the_observed_ones(at_0048: str) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    third, _ = book.allocation()
    discrepancy = book.discrepancy()
    _alembic(at_0048, "upgrade", "0049")

    for observed in ([second, third], [], [second]):
        with pytest.raises(DBAPIError) as caught:
            book.proposal(discrepancy, first, observed)
        assert _constraint(caught.value) == _NEW_CHECK
    assert _query(at_0048, "SELECT count(*) FROM booking_proposals") == [(0,)]


def test_the_check_is_renamed_and_the_old_one_is_gone(at_0048: str) -> None:
    _alembic(at_0048, "upgrade", "0049")

    names = {
        row[0]
        for row in _query(
            at_0048,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'booking_proposals'::regclass "
            "AND contype = 'c'",
        )
    }

    assert _NEW_CHECK in names
    assert _OLD_CHECK not in names


def test_one_venue_fill_may_close_several_allocations_but_never_one_twice(at_0048: str) -> None:
    book = Book(at_0048)
    first, first_attempt = book.allocation()
    second, second_attempt = book.allocation()
    book.ledger_row(first, first_attempt, fill="VF-1")
    with pytest.raises(DBAPIError) as before:
        book.ledger_row(second, second_attempt, fill="VF-1")
    assert _constraint(before.value) == _LEDGER_UNIQUE

    _alembic(at_0048, "upgrade", "0049")
    book.ledger_row(second, second_attempt, fill="VF-1")
    with pytest.raises(DBAPIError) as twice:
        book.ledger_row(second, second_attempt, fill="VF-1")

    assert _constraint(twice.value) == _LEDGER_UNIQUE
    rows = _query(at_0048, "SELECT count(*) FROM ledger_entries WHERE exchange_fill_id = 'VF-1'")
    assert rows == [(2,)]


def test_the_ledger_constraint_keeps_its_name_and_adds_only_the_allocation(at_0048: str) -> None:
    _alembic(at_0048, "upgrade", "0049")

    [(columns,)] = _query(at_0048, _LEDGER_UNIQUE_DEFINITION)
    assert columns == "UNIQUE (user_id, exchange, venue, exchange_fill_id, allocation_id)"


def test_no_existing_row_changes(at_0048: str) -> None:
    book = Book(at_0048)
    first, attempt = book.allocation()
    discrepancy = book.discrepancy()
    book.proposal(discrepancy, first, [first])
    book.ledger_row(first, attempt, fill="VF-3")
    before = _snapshot(at_0048)

    _alembic(at_0048, "upgrade", "0049")

    assert _snapshot(at_0048) == before


def test_downgrade_refuses_while_a_shared_proposal_exists_and_changes_nothing(
    at_0048: str,
) -> None:
    book = Book(at_0048)
    first, _ = book.allocation()
    second, _ = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    book.proposal(book.discrepancy(), first, [first, second])
    before = _snapshot(at_0048)

    with pytest.raises(RuntimeError, match="shared"):
        _alembic(at_0048, "downgrade", "0048")

    assert _snapshot(at_0048) == before
    assert _has_table(at_0048, _TABLE)
    assert _query(at_0048, "SELECT version_num FROM alembic_version") == [("0049",)]


def test_downgrade_refuses_while_a_fill_is_recorded_under_two_allocations(at_0048: str) -> None:
    book = Book(at_0048)
    first, first_attempt = book.allocation()
    second, second_attempt = book.allocation()
    _alembic(at_0048, "upgrade", "0049")
    book.ledger_row(first, first_attempt, fill="VF-4")
    book.ledger_row(second, second_attempt, fill="VF-4")

    with pytest.raises(RuntimeError, match="VF-4"):
        _alembic(at_0048, "downgrade", "0048")

    assert _query(at_0048, "SELECT version_num FROM alembic_version") == [("0049",)]
    assert _query(at_0048, "SELECT count(*) FROM ledger_entries") == [(2,)]


def test_downgrade_restores_0048_and_the_upgrade_runs_again(at_0048: str) -> None:
    book = Book(at_0048)
    first, attempt = book.allocation()
    second, second_attempt = book.allocation()
    discrepancy = book.discrepancy()
    book.proposal(discrepancy, first, [first])
    book.ledger_row(first, attempt, fill="VF-5")
    before = _snapshot(at_0048)
    _alembic(at_0048, "upgrade", "0049")
    other = book.discrepancy("CCCUSDT")
    shared = book.proposal(other, first, [first, second])
    book.share(shared, first)
    _query(at_0048, "DELETE FROM booking_proposals WHERE id = :p", {"p": shared})

    _alembic(at_0048, "downgrade", "0048")

    assert not _has_table(at_0048, _TABLE)
    names = {
        row[0]
        for row in _query(
            at_0048,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'booking_proposals'::regclass "
            "AND contype = 'c'",
        )
    }
    assert _OLD_CHECK in names
    assert _NEW_CHECK not in names
    with pytest.raises(DBAPIError) as caught:
        book.ledger_row(second, second_attempt, fill="VF-5")
    assert _constraint(caught.value) == _LEDGER_UNIQUE
    [(definition,)] = _query(at_0048, _LEDGER_UNIQUE_DEFINITION)
    assert definition == "UNIQUE (user_id, exchange, venue, exchange_fill_id)"
    assert {k: v for k, v in _snapshot(at_0048).items() if k != "reconciliation_discrepancies"} == {
        k: v for k, v in before.items() if k != "reconciliation_discrepancies"
    }

    _alembic(at_0048, "upgrade", "0049")

    assert _has_table(at_0048, _TABLE)
