"""Tier B, manual-trading MT.3 (S4): a full close SHARED by several allocations is
booked automatically, on real PostgreSQL.

A flat venue under two or more open allocations on one side is one close at the
venue. The sweep freezes ONE proposal for it, holding how each fill is shared out
over the allocations; approval writes, in one transaction or not at all, one
attempt per allocation and one ledger row per share, each carrying the venue's own
fill id. Every allocation then nets to exactly zero.

Symbols follow R21: the ledger's open fills are ``STX<id>USDT.P``, the discrepancy
row and the venue's fills are ``STX<id>USDT``, one market per scenario (the nets are
read for a user's whole market, and the ledger is append-only). Only the clock, the
USD rate, the venue's fill reader and the job queue are fakes.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from strategy_manager.execution.application.ports import FillRecord
from strategy_manager.execution.domain.execution_attempt import (
    ExecutionAttempt,
    ExecutionCause,
    ExecutionOrigin,
    ExecutionStatus,
)
from strategy_manager.execution.domain.order import OrderSide
from strategy_manager.reconciliation.application.approve_booking import ApproveOutcome
from strategy_manager.reconciliation.application.auto_book_pending import AUTO_BOOKING_ACTOR
from strategy_manager.reconciliation.application.ports import (
    BookingProposalRecord,
    BookingWriteOutcome,
    NewBookingProposal,
    ProposalShare,
)
from strategy_manager.reconciliation.domain.booking import BookingRefusal
from strategy_manager.reconciliation.infrastructure.booking_proposal_repository import (
    SqlAlchemyBookingProposalRepository,
    _Row,
    _to_domain,
)
from strategy_manager.reconciliation.infrastructure.booking_writer import SqlAlchemyBookingWriter
from tests.ledger.infrastructure.conftest import seed_execution_attempt
from tests.owner import OWNER_ID
from tests.reconciliation.application.auto_booking_support import (
    NOW,
    POOL,
    VENUE_FILLED_AT,
    FakeVenueFillReader,
    RecordingQueue,
    SharedScenario,
    build_approve_booking,
    build_prepare_booking,
    claimed_job,
    held_base,
    real_allocation_nets,
    record_extra_fill,
    reset_process_memory,
    run_job,
    seed_open_allocation,
    seed_shared_scenario,
    throwaway_database,
    venue_fill,
)
from tests.reconciliation.application.test_auto_booking_concurrency import (
    _BOUNDED_WAIT_SECONDS,
    _WAIT_SECONDS,
    _await_event,
    _GatedCommit,
    _waits_on_the_row_lock,
)

pytestmark = pytest.mark.integration

_PRICE = "7.77"
_APPROVE_LOGGER = "strategy_manager.reconciliation.application.approve_booking"
_PREPARE_LOGGER = "strategy_manager.reconciliation.application.prepare_booking"


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    yield from throwaway_database("strategy_manager_test_shared_close")


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, pool_pre_ping=True)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> AsyncIterator[None]:
    reset_process_memory()
    yield
    async with engine.begin() as conn:
        # ``ledger_entries``/``execution_attempts`` are append-only and never cleared:
        # every scenario owns random ids and a market of its own.
        await conn.execute(text("TRUNCATE reconciliation_discrepancies CASCADE"))


# --- Helpers -----------------------------------------------------------------


def _fills(scenario: SharedScenario, *quantities: str, **kwargs: str) -> FakeVenueFillReader:
    """The venue's fills of the close, one per quantity, a second apart."""

    return FakeVenueFillReader(
        [
            venue_fill(
                quantity,
                price=_PRICE,
                filled_at=VENUE_FILLED_AT + timedelta(seconds=index),
                market=scenario.market,
                **kwargs,
            )
            for index, quantity in enumerate(quantities)
        ]
    )


async def _prepare(
    session_factory: async_sessionmaker[AsyncSession], reader: FakeVenueFillReader
) -> Any:
    async with session_factory() as session:
        return await build_prepare_booking(session, reader).sweep(claimed_job().id)


async def _proposals(
    session_factory: async_sessionmaker[AsyncSession], discrepancy_id: UUID
) -> list[BookingProposalRecord]:
    async with session_factory() as session:
        return [
            p
            for p in await SqlAlchemyBookingProposalRepository(session).list_pending()
            if p.discrepancy_id == discrepancy_id
        ]


async def _the_proposal(
    session_factory: async_sessionmaker[AsyncSession],
    scenario: SharedScenario,
    reader: FakeVenueFillReader,
) -> BookingProposalRecord:
    result = await _prepare(session_factory, reader)
    assert result.proposals_prepared == 1, result.refusals
    [proposal] = await _proposals(session_factory, scenario.discrepancy_id)
    return proposal


async def _approve(
    session_factory: async_sessionmaker[AsyncSession], proposal_id: UUID
) -> Any:
    async with session_factory() as session:
        return await build_approve_booking(session).approve(proposal_id, "owner")


async def _rows(
    session_factory: async_sessionmaker[AsyncSession], sql: str, **params: Any
) -> list[dict[str, Any]]:
    async with session_factory() as session:
        return [dict(row) for row in (await session.execute(text(sql), params)).mappings().all()]


async def _closing_rows(
    session_factory: async_sessionmaker[AsyncSession], scenario: SharedScenario
) -> list[dict[str, Any]]:
    """The ledger rows carrying a venue's own fill id (``VF-...``) for the scenario's
    allocations: what a booking writes, which the seeded OPEN fills are not."""

    return await _rows(
        session_factory,
        "SELECT * FROM ledger_entries WHERE allocation_id = ANY(:ids) "
        "AND exchange_fill_id LIKE 'VF-%' ORDER BY allocation_id, filled_at, exchange_fill_id",
        ids=list(scenario.allocation_ids),
    )


async def _attempts(
    session_factory: async_sessionmaker[AsyncSession], scenario: SharedScenario
) -> list[dict[str, Any]]:
    return await _rows(
        session_factory,
        "SELECT * FROM execution_attempts WHERE closes_allocation_id = ANY(:ids) "
        "ORDER BY closes_allocation_id",
        ids=list(scenario.allocation_ids),
    )


async def _nets(
    session_factory: async_sessionmaker[AsyncSession], scenario: SharedScenario
) -> dict[UUID, Decimal]:
    async with session_factory() as session:
        return dict(
            await real_allocation_nets(session).nets_for(OWNER_ID, POOL, scenario.market)
        )


async def _proposal_row(
    session_factory: async_sessionmaker[AsyncSession], proposal_id: UUID
) -> dict[str, Any]:
    [row] = await _rows(
        session_factory, "SELECT * FROM booking_proposals WHERE id = :id", id=proposal_id
    )
    return row


async def _count(session_factory: async_sessionmaker[AsyncSession], table: str) -> int:
    rows = await _rows(session_factory, f"SELECT count(*) AS n FROM {table}")  # noqa: S608
    return int(rows[0]["n"])


# =============================================================================
# The writer: all of the attempts and rows, or none
# =============================================================================


def _attempt(
    scenario: SharedScenario, index: int, client_order_id: str, quantity: str = "0.1"
) -> ExecutionAttempt:
    return ExecutionAttempt(
        id=uuid4(),
        reservation_id=None,
        closes_allocation_id=scenario.allocation_ids[index],
        exchange=POOL[0],
        venue=POOL[1],
        settlement_currency=POOL[2],
        symbol=scenario.market,
        side=OrderSide.SELL,
        quantity=Decimal(quantity),
        quote_amount=None,
        leverage=None,
        status=ExecutionStatus.FILLED,
        origin=ExecutionOrigin.VENUE,
        cause=ExecutionCause.MANUAL,
        client_order_id=client_order_id,
    )


def _record(
    scenario: SharedScenario, index: int, attempt: ExecutionAttempt, fill_id: str
) -> FillRecord:
    return FillRecord(
        user_id=OWNER_ID,
        strategy_id=scenario.strategy_ids[index],
        allocation_id=scenario.allocation_ids[index],
        execution_attempt_id=attempt.id,
        exchange=POOL[0],
        venue=POOL[1],
        settlement_currency=POOL[2],
        symbol=scenario.market,
        side="SELL",
        quantity=Decimal("0.1"),
        price=Decimal("2.6"),
        fee=Decimal("0"),
        fee_currency="USDT",
        notional=Decimal("0.26"),
        exchange_order_id=f"O-{fill_id}",
        exchange_fill_id=fill_id,
        filled_at=VENUE_FILLED_AT,
        usd_rate_at_fill=Decimal("1"),
    )


async def test_write_many_writes_every_attempt_and_every_row(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    fill_id = f"VF-{uuid4()}"
    first = _attempt(scenario, 0, f"vnu:{uuid4()}#1")
    second = _attempt(scenario, 1, f"vnu:{uuid4()}#2")

    async with session_factory() as session:
        result = await SqlAlchemyBookingWriter(session).write_many(
            [
                (first, [_record(scenario, 0, first, fill_id)]),
                (second, [_record(scenario, 1, second, fill_id)]),
            ]
        )
        await session.commit()

    assert result.outcome is BookingWriteOutcome.WRITTEN
    assert result.execution_attempt_id == first.id
    assert result.fills_written == 2
    assert len(await _attempts(session_factory, scenario)) == 2
    assert [r["exchange_fill_id"] for r in await _closing_rows(session_factory, scenario)] == [
        fill_id,
        fill_id,
    ]


async def test_write_many_writes_nothing_when_the_second_attempt_collides(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    taken = f"vnu:{uuid4()}#2"
    async with session_factory() as session:
        existing = _attempt(scenario, 1, taken)
        written = await SqlAlchemyBookingWriter(session).write(
            existing, [_record(scenario, 1, existing, f"VF-{uuid4()}")]
        )
        assert written.outcome is BookingWriteOutcome.WRITTEN
        await session.commit()
    before = (
        await _attempts(session_factory, scenario),
        await _closing_rows(session_factory, scenario),
    )

    fill_id = f"VF-{uuid4()}"
    first = _attempt(scenario, 0, f"vnu:{uuid4()}#1")
    second = _attempt(scenario, 1, taken)
    async with session_factory() as session:
        result = await SqlAlchemyBookingWriter(session).write_many(
            [
                (first, [_record(scenario, 0, first, fill_id)]),
                (second, [_record(scenario, 1, second, fill_id)]),
            ]
        )
        await session.commit()

    assert result.outcome is BookingWriteOutcome.ALREADY_RECORDED
    assert result.reason == "execution_attempts_client_order_id_key"
    assert result.fills_written == 0
    assert (
        await _attempts(session_factory, scenario),
        await _closing_rows(session_factory, scenario),
    ) == before


async def test_write_many_writes_nothing_when_a_fill_is_already_recorded_for_its_allocation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    fill_id = f"VF-{uuid4()}"
    async with session_factory() as session:
        existing = _attempt(scenario, 1, f"vnu:{uuid4()}#9")
        await SqlAlchemyBookingWriter(session).write(
            existing, [_record(scenario, 1, existing, fill_id)]
        )
        await session.commit()
    before = (
        await _attempts(session_factory, scenario),
        await _closing_rows(session_factory, scenario),
    )

    first = _attempt(scenario, 0, f"vnu:{uuid4()}#1")
    second = _attempt(scenario, 1, f"vnu:{uuid4()}#2")
    async with session_factory() as session:
        result = await SqlAlchemyBookingWriter(session).write_many(
            [
                (first, [_record(scenario, 0, first, fill_id)]),
                (second, [_record(scenario, 1, second, fill_id)]),
            ]
        )
        await session.commit()

    assert result.outcome is BookingWriteOutcome.ALREADY_RECORDED
    assert result.reason == "ux_ledger_exchange_fill"
    assert (
        await _attempts(session_factory, scenario),
        await _closing_rows(session_factory, scenario),
    ) == before


async def test_one_fill_is_never_recorded_twice_for_the_same_allocation_but_may_close_another(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    fill_id = f"VF-{uuid4()}"

    async with session_factory() as session:
        writer = SqlAlchemyBookingWriter(session)
        one = _attempt(scenario, 0, f"vnu:{uuid4()}#1")
        other = _attempt(scenario, 1, f"vnu:{uuid4()}#1")
        again = _attempt(scenario, 0, f"vnu:{uuid4()}#1")
        first = await writer.write(one, [_record(scenario, 0, one, fill_id)])
        second = await writer.write(other, [_record(scenario, 1, other, fill_id)])
        refused = await writer.write(again, [_record(scenario, 0, again, fill_id)])
        await session.commit()

    assert first.outcome is BookingWriteOutcome.WRITTEN
    assert second.outcome is BookingWriteOutcome.WRITTEN
    assert refused.outcome is BookingWriteOutcome.ALREADY_RECORDED
    assert refused.reason == "ux_ledger_exchange_fill"
    assert len(await _closing_rows(session_factory, scenario)) == 2


# =============================================================================
# Prepare: one proposal for the whole close
# =============================================================================


async def test_a_close_over_two_allocations_is_frozen_as_one_proposal_with_its_shares(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    reader = _fills(scenario, "0.5")

    proposal = await _the_proposal(session_factory, scenario, reader)

    [fill] = reader.fills
    assert proposal.is_shared
    assert proposal.observed_allocation_ids == scenario.allocation_ids
    assert proposal.allocation_id == scenario.allocation_ids[0]
    assert proposal.strategy_id == scenario.strategy_ids[0]
    assert proposal.side == "SELL"
    assert proposal.quantity == Decimal("0.5")
    assert proposal.symbol == scenario.market
    assert proposal.client_order_id == f"vnu:{POOL[0]}:fill:{fill.exchange_fill_id}"
    assert proposal.shares == tuple(
        ProposalShare(a, s, fill.exchange_fill_id, scenario.nets[a], Decimal("0"))
        for a, s in zip(scenario.allocation_ids, scenario.strategy_ids, strict=True)
    )


async def test_several_fills_are_shared_so_each_allocation_and_each_fill_adds_up_exactly(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    reader = _fills(scenario, "0.3", "0.2")
    first_fill, second_fill = reader.fills

    proposal = await _the_proposal(session_factory, scenario, reader)

    by_allocation: dict[UUID, Decimal] = {}
    by_fill: dict[str, Decimal] = {}
    for share in proposal.shares:
        by_allocation[share.allocation_id] = (
            by_allocation.get(share.allocation_id, Decimal(0)) + share.quantity
        )
        by_fill[share.exchange_fill_id] = (
            by_fill.get(share.exchange_fill_id, Decimal(0)) + share.quantity
        )
    assert by_allocation == scenario.nets
    assert by_fill == {
        first_fill.exchange_fill_id: Decimal("0.3"),
        second_fill.exchange_fill_id: Decimal("0.2"),
    }
    # Proportional: the allocation of 0.2 takes 0.12 of the 0.3 fill and 0.08 of the 0.2 one.
    small = next(a for a, net in scenario.nets.items() if net == Decimal("0.2"))
    taken = {s.exchange_fill_id: s.quantity for s in proposal.shares if s.allocation_id == small}
    assert taken == {
        first_fill.exchange_fill_id: Decimal("0.12"),
        second_fill.exchange_fill_id: Decimal("0.08"),
    }


async def test_a_fee_is_shared_in_the_same_proportion_and_the_price_stays_the_fills(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))

    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5", fee="0.1"))

    small = next(a for a, net in scenario.nets.items() if net == Decimal("0.2"))
    large = next(a for a, net in scenario.nets.items() if net == Decimal("0.3"))
    assert {s.allocation_id: s.fee for s in proposal.shares} == {
        small: Decimal("0.04"),
        large: Decimal("0.06"),
    }
    assert [f.price for f in proposal.fills] == [Decimal(_PRICE)]


async def test_a_close_over_opposite_sides_is_refused_and_logged(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(
        session_factory, nets=("0.3", "0.2"), sides=("BUY", "SELL")
    )
    caplog.set_level(logging.WARNING, logger=_PREPARE_LOGGER)

    result = await _prepare(session_factory, _fills(scenario, "0.1"))

    assert result.proposals_prepared == 0
    assert result.refusals == {scenario.discrepancy_id: BookingRefusal.OPPOSITE_SIDES}
    assert await _proposals(session_factory, scenario.discrepancy_id) == []
    assert any(
        str(scenario.discrepancy_id) in r.getMessage() and r.levelno == logging.WARNING
        for r in caplog.records
    )


async def test_a_fee_in_the_base_coin_is_refused_for_a_shared_close(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    # 0.499 plus the 0.001 fee paid in the base coin is what the nets lost: the match passes.
    reader = _fills(scenario, "0.499", fee="0.001", fee_currency="STX")

    result = await _prepare(session_factory, reader)

    assert result.refusals == {scenario.discrepancy_id: BookingRefusal.BASE_FEE_SHARED}
    assert await _proposals(session_factory, scenario.discrepancy_id) == []


async def test_a_fill_of_an_order_this_system_placed_is_refused_for_a_shared_close(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    reader = _fills(scenario, "0.5")
    await seed_execution_attempt(
        session_factory,
        attempt_id=uuid4(),
        closes_allocation_id=scenario.allocation_ids[1],
        exchange=POOL[0],
        venue=POOL[1],
        settlement_currency=POOL[2],
        symbol=scenario.ledger_symbol,
        status="FILLED",
        exchange_order_id=reader.fills[0].exchange_order_id,
    )

    result = await _prepare(session_factory, reader)

    assert result.refusals == {scenario.discrepancy_id: BookingRefusal.SYSTEM_ORDER_FILL}
    assert await _proposals(session_factory, scenario.discrepancy_id) == []


async def test_a_fill_already_booked_to_one_allocation_is_never_booked_again(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    reader = _fills(scenario, "0.5")
    # The fill closed one allocation already: it is "recorded" whichever allocation holds it.
    await record_extra_fill(
        session_factory,
        strategy_id=scenario.strategy_ids[0],
        allocation_id=scenario.allocation_ids[0],
        side="SELL",
        quantity="0.1",
        fill_id=reader.fills[0].exchange_fill_id,
        ledger_symbol=scenario.ledger_symbol,
    )

    result = await _prepare(session_factory, reader)

    assert result.refusals == {scenario.discrepancy_id: BookingRefusal.ZERO_UNRECORDED}


async def test_nets_the_ledger_moved_since_the_scan_refuse_the_split(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(
        session_factory, nets=("0.2", "0.4"), discrepancy_ledger_net="0.5"
    )

    result = await _prepare(session_factory, _fills(scenario, "0.5"))

    assert result.refusals == {scenario.discrepancy_id: BookingRefusal.SPLIT_REFUSED}
    assert await _proposals(session_factory, scenario.discrepancy_id) == []


async def test_the_open_allocations_of_the_ledger_must_be_the_ones_the_scan_named(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE reconciliation_discrepancies SET open_allocation_ids = "
                "CAST(:ids AS uuid[]) WHERE id = :id"
            ),
            {"ids": [scenario.allocation_ids[0], uuid4()], "id": scenario.discrepancy_id},
        )
        await session.commit()

    result = await _prepare(session_factory, _fills(scenario, "0.5"))

    assert result.refusals == {scenario.discrepancy_id: BookingRefusal.SPLIT_REFUSED}


# =============================================================================
# Approve: all of it, or none
# =============================================================================


async def test_approval_closes_every_allocation_to_exactly_zero_with_the_venues_own_fill_ids(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    reader = _fills(scenario, "0.3", "0.2")
    proposal = await _the_proposal(session_factory, scenario, reader)

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.APPROVED
    assert result.ledger_rows == 4
    attempts = await _attempts(session_factory, scenario)
    assert [a["closes_allocation_id"] for a in attempts] == list(scenario.allocation_ids)
    for number, (attempt, allocation) in enumerate(
        zip(attempts, scenario.allocation_ids, strict=True), start=1
    ):
        assert attempt["origin"] == "VENUE"
        assert attempt["cause"] == "MANUAL"
        assert attempt["status"] == "FILLED"
        assert attempt["side"] == "SELL"
        assert attempt["symbol"] == scenario.market
        assert attempt["client_order_id"] == f"{proposal.client_order_id}#{number}"
        assert attempt["quantity"] == scenario.nets[allocation]
    stored = await _proposal_row(session_factory, proposal.id)
    assert stored["state"] == "APPROVED"
    assert stored["execution_attempt_id"] == attempts[0]["id"] == result.execution_attempt_id

    rows = await _closing_rows(session_factory, scenario)
    assert len(rows) == 4
    assert {r["exchange_fill_id"] for r in rows} == {f.exchange_fill_id for f in reader.fills}
    expected = {(s.allocation_id, s.exchange_fill_id): s for s in proposal.shares}
    for row in rows:
        share = expected[(row["allocation_id"], row["exchange_fill_id"])]
        index = scenario.allocation_ids.index(row["allocation_id"])
        assert row["strategy_id"] == scenario.strategy_ids[index] == share.strategy_id
        assert row["user_id"] == OWNER_ID
        assert row["quantity"] == share.quantity
        assert row["price"] == Decimal(_PRICE)
        assert row["notional"] == share.quantity * Decimal(_PRICE)
        assert row["symbol"] == scenario.market
        assert row["side"] == "SELL"
        assert row["execution_attempt_id"] == attempts[index]["id"]
    for allocation in scenario.allocation_ids:
        total = sum(
            (r["quantity"] for r in rows if r["allocation_id"] == allocation), Decimal(0)
        )
        assert total == scenario.nets[allocation]

    assert await _nets(session_factory, scenario) == {}
    for strategy in scenario.strategy_ids:
        assert await held_base(session_factory, strategy, scenario.market) == Decimal("0")


async def test_approval_changes_nothing_but_the_shared_bookings_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    other = await seed_shared_scenario(session_factory, nets=("0.7", "0.1"))
    discrepancies = "SELECT to_jsonb(t)::text AS j FROM reconciliation_discrepancies t ORDER BY 1"
    before_discrepancies = await _rows(session_factory, discrepancies)
    before_ledger = await _count(session_factory, "ledger_entries")
    before_attempts = await _count(session_factory, "execution_attempts")
    before_safety = await _count(session_factory, "safety_events")

    await _approve(session_factory, proposal.id)

    assert await _rows(session_factory, discrepancies) == before_discrepancies
    assert await _count(session_factory, "ledger_entries") == before_ledger + 2
    assert await _count(session_factory, "execution_attempts") == before_attempts + 2
    assert await _count(session_factory, "safety_events") == before_safety
    assert await _attempts(session_factory, other) == []
    assert await _nets(session_factory, other) == other.nets


async def test_a_shared_booking_logs_the_discrepancy_the_allocations_and_their_quantities_only(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(
        session_factory, scenario, _fills(scenario, "0.5", fee="0.0123")
    )
    caplog.set_level(logging.INFO, logger=_APPROVE_LOGGER)

    await _approve(session_factory, proposal.id)

    lines = [r for r in caplog.records if r.name == _APPROVE_LOGGER and "shared" in r.getMessage()]
    assert len(lines) == 1
    message = lines[0].getMessage()
    assert lines[0].levelno == logging.INFO
    assert str(scenario.discrepancy_id) in message
    for allocation in scenario.allocation_ids:
        assert f"{allocation}={scenario.nets[allocation]}" in message
    for private in (_PRICE, "0.0123", "@"):
        assert private not in message


@pytest.mark.parametrize("which", [0, 1])
async def test_a_close_in_flight_on_any_of_the_strategies_makes_the_proposal_stale(
    session_factory: async_sessionmaker[AsyncSession], which: int
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    await seed_execution_attempt(
        session_factory,
        attempt_id=uuid4(),
        closes_allocation_id=scenario.allocation_ids[which],
        exchange=POOL[0],
        venue=POOL[1],
        settlement_currency=POOL[2],
        symbol=scenario.ledger_symbol,
        status="SUBMITTED",
    )

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert str(scenario.strategy_ids[which]) in (result.reason or "")
    assert await _closing_rows(session_factory, scenario) == []
    assert (await _proposal_row(session_factory, proposal.id))["state"] == "SUPERSEDED"


async def test_a_net_that_moved_since_the_proposal_makes_it_stale_whichever_allocation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    # The second allocation bought a little more; the discrepancy row still says what the
    # scan said, so only the allocation's OWN net can tell.
    await record_extra_fill(
        session_factory,
        strategy_id=scenario.strategy_ids[1],
        allocation_id=scenario.allocation_ids[1],
        side="BUY",
        quantity="0.05",
        ledger_symbol=scenario.ledger_symbol,
    )
    attempts_before = await _attempts(session_factory, scenario)

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert str(scenario.allocation_ids[1]) in (result.reason or "")
    assert await _closing_rows(session_factory, scenario) == []
    assert await _attempts(session_factory, scenario) == attempts_before


async def test_stored_shares_that_no_longer_add_up_make_the_proposal_stale(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    # A fee share changed in storage: every net still matches, so only the re-check of
    # the shares themselves can tell that they no longer add up to the fill's fee.
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE booking_proposal_shares SET fee = fee + 0.001 "
                "WHERE proposal_id = :proposal AND allocation_id = :allocation"
            ),
            {"proposal": proposal.id, "allocation": scenario.allocation_ids[0]},
        )
        await session.commit()
    attempts_before = await _attempts(session_factory, scenario)

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert "not a consistent split" in (result.reason or "")
    assert await _closing_rows(session_factory, scenario) == []
    assert await _attempts(session_factory, scenario) == attempts_before


async def test_a_change_in_the_set_of_allocations_makes_the_proposal_stale(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE reconciliation_discrepancies SET open_allocation_ids = "
                "CAST(:ids AS uuid[]) WHERE id = :id"
            ),
            {"ids": [scenario.allocation_ids[0]], "id": scenario.discrepancy_id},
        )
        await session.commit()

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert "open_allocation_ids" in (result.reason or "")
    assert await _closing_rows(session_factory, scenario) == []


async def test_an_allocation_that_opened_on_the_market_since_makes_the_proposal_stale(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    # A third allocation opens on the same market; the discrepancy row is still the old one.
    _, newcomer = await seed_open_allocation(
        session_factory, quantity="0.1", ledger_symbol=scenario.ledger_symbol
    )

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert str(newcomer) in (result.reason or "")
    assert await _closing_rows(session_factory, scenario) == []


async def test_a_collision_on_the_second_allocation_leaves_no_row_of_the_first(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    reader = _fills(scenario, "0.5")
    proposal = await _the_proposal(session_factory, scenario, reader)
    # The venue's fill is recorded for the SECOND allocation by something else, net-neutral
    # (a sell and a buy of the same size), so the proposal is still fresh when it is approved.
    fill_id = reader.fills[0].exchange_fill_id
    await record_extra_fill(
        session_factory,
        strategy_id=scenario.strategy_ids[1],
        allocation_id=scenario.allocation_ids[1],
        side="SELL",
        quantity="0.05",
        fill_id=fill_id,
        ledger_symbol=scenario.ledger_symbol,
    )
    await record_extra_fill(
        session_factory,
        strategy_id=scenario.strategy_ids[1],
        allocation_id=scenario.allocation_ids[1],
        side="BUY",
        quantity="0.05",
        ledger_symbol=scenario.ledger_symbol,
    )
    attempts_before = await _attempts(session_factory, scenario)

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert "ux_ledger_exchange_fill" in (result.reason or "")
    assert await _attempts(session_factory, scenario) == attempts_before
    rows = await _closing_rows(session_factory, scenario)
    assert [(r["allocation_id"], r["exchange_fill_id"]) for r in rows] == [
        (scenario.allocation_ids[1], fill_id)
    ]
    assert await _nets(session_factory, scenario) == scenario.nets


async def test_approving_a_second_proposal_of_the_same_close_writes_nothing_more(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))
    assert (await _approve(session_factory, proposal.id)).outcome is ApproveOutcome.APPROVED
    rows_before = await _closing_rows(session_factory, scenario)
    attempts_before = await _attempts(session_factory, scenario)

    # The same proposal again: it is no longer PENDING.
    assert (await _approve(session_factory, proposal.id)).outcome is ApproveOutcome.ALREADY_DECIDED

    # A fresh PENDING copy of it (what a later sweep could freeze if the scan had not yet
    # resolved the row): same frozen content, same client order id.
    async with session_factory() as session:
        copy = await SqlAlchemyBookingProposalRepository(session).insert(
            NewBookingProposal(
                user_id=proposal.user_id,
                discrepancy_id=proposal.discrepancy_id,
                exchange=proposal.exchange,
                venue=proposal.venue,
                settlement_currency=proposal.settlement_currency,
                symbol=proposal.symbol,
                kind=proposal.kind,
                allocation_id=proposal.allocation_id,
                strategy_id=proposal.strategy_id,
                side=proposal.side,
                quantity=proposal.quantity,
                observed_venue_net_base=proposal.observed_venue_net_base,
                observed_ledger_net_base=proposal.observed_ledger_net_base,
                observed_allocation_ids=proposal.observed_allocation_ids,
                fills=proposal.fills,
                client_order_id=proposal.client_order_id,
                expires_at=NOW + timedelta(hours=1),
                prepared_by_job_id=uuid4(),
                shares=proposal.shares,
            )
        )
        await session.commit()
    assert copy is not None

    result = await _approve(session_factory, copy.id)

    assert result.outcome is ApproveOutcome.SUPERSEDED
    assert await _closing_rows(session_factory, scenario) == rows_before
    assert await _attempts(session_factory, scenario) == attempts_before


async def test_the_whole_job_books_a_shared_close_automatically(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3", "0.1"))
    reader = _fills(scenario, "0.4", "0.2")

    await run_job(session_factory, reader, RecordingQueue())

    [state] = await _rows(
        session_factory,
        "SELECT state, decided_by FROM booking_proposals WHERE discrepancy_id = :d",
        d=scenario.discrepancy_id,
    )
    assert (state["state"], state["decided_by"]) == ("APPROVED", AUTO_BOOKING_ACTOR)
    assert len(await _attempts(session_factory, scenario)) == 3
    assert await _nets(session_factory, scenario) == {}

    # Running it again writes nothing more.
    rows = await _closing_rows(session_factory, scenario)
    await run_job(session_factory, reader, RecordingQueue())
    assert await _closing_rows(session_factory, scenario) == rows


async def test_a_short_close_is_shared_the_same_way_with_buys(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(
        session_factory, nets=("0.2", "0.3"), sides=("SELL", "SELL")
    )
    proposal = await _the_proposal(
        session_factory, scenario, _fills(scenario, "0.5", side="BUY")
    )

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.APPROVED
    assert proposal.side == "BUY"
    assert {a["side"] for a in await _attempts(session_factory, scenario)} == {"BUY"}
    assert await _nets(session_factory, scenario) == {}


async def test_a_single_allocation_booking_writes_exactly_what_it_always_did(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    reader = _fills(scenario, "0.3", "0.2")
    proposal = await _the_proposal(session_factory, scenario, reader)

    result = await _approve(session_factory, proposal.id)

    assert result.outcome is ApproveOutcome.APPROVED
    assert not proposal.is_shared and proposal.shares == ()
    [attempt] = await _attempts(session_factory, scenario)
    assert attempt["client_order_id"] == proposal.client_order_id
    assert "#" not in attempt["client_order_id"]
    assert attempt["quantity"] == Decimal("0.5")
    assert result.execution_attempt_id == attempt["id"]
    rows = await _closing_rows(session_factory, scenario)
    assert [(r["exchange_fill_id"], r["quantity"], r["fee"]) for r in rows] == [
        (f.exchange_fill_id, f.quantity, f.fee) for f in reader.fills
    ]
    assert {r["allocation_id"] for r in rows} == set(scenario.allocation_ids)
    assert await _count(session_factory, "booking_proposal_shares") == 0


# =============================================================================
# Concurrency: the second approval of one shared proposal waits, then writes nothing
# =============================================================================


class _UnlockedProposals(SqlAlchemyBookingProposalRepository):
    """``get_for_update`` WITHOUT ``with_for_update()``: the mutation that proves the
    wait below is the row lock and nothing else."""

    async def get_for_update(self, proposal_id: UUID) -> BookingProposalRecord:
        row = (
            await self._session.execute(select(_Row).where(_Row.id == proposal_id))
        ).scalar_one()
        return _to_domain(row, (await self._shares_of([row.id])).get(row.id, ()))


async def _hold_the_lock_with_a_booking(
    session_factory: async_sessionmaker[AsyncSession], proposal: BookingProposalRecord
) -> tuple[asyncio.Task[Any], _GatedCommit, AsyncSession]:
    session = session_factory()
    gate = _GatedCommit(await session.__aenter__())
    approval = build_approve_booking(session, commit=gate)
    task = asyncio.create_task(approval.approve(proposal.id, decided_by="owner"))
    await _await_event(gate.reached)
    return task, gate, session


async def _a_second_approval(
    session_factory: async_sessionmaker[AsyncSession], proposal_id: UUID, *, unlocked: bool
) -> Any:
    async with session_factory() as session:
        proposals: SqlAlchemyBookingProposalRepository = (
            _UnlockedProposals(session)
            if unlocked
            else SqlAlchemyBookingProposalRepository(session)
        )
        return await build_approve_booking(session, proposals=proposals).approve(
            proposal_id, decided_by="owner"
        )


async def test_two_approvals_of_one_shared_proposal_the_second_waits_and_writes_nothing(
    engine: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))

    first, gate, first_session = await _hold_the_lock_with_a_booking(session_factory, proposal)
    try:
        second = asyncio.create_task(
            _a_second_approval(session_factory, proposal.id, unlocked=False)
        )

        assert await _waits_on_the_row_lock(engine)
        done, _ = await asyncio.wait({second}, timeout=_BOUNDED_WAIT_SECONDS)
        assert not second.done()
        assert not done
        # While the first holds the lock nothing of it is visible to anybody else.
        assert await _attempts(session_factory, scenario) == []

        gate.release.set()
        result = await asyncio.wait_for(second, timeout=_WAIT_SECONDS)
        await asyncio.wait_for(first, timeout=_WAIT_SECONDS)
    finally:
        gate.release.set()
        await asyncio.gather(first, return_exceptions=True)
        await first_session.__aexit__(None, None, None)

    assert result.outcome is ApproveOutcome.ALREADY_DECIDED
    assert len(await _attempts(session_factory, scenario)) == 2
    assert len(await _closing_rows(session_factory, scenario)) == 2


async def test_without_the_row_lock_the_second_approval_does_not_wait(
    engine: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """The wait above means something: with ``FOR UPDATE`` removed the second actor
    runs straight past the first and nobody is waiting on a locked row."""

    scenario = await seed_shared_scenario(session_factory)
    proposal = await _the_proposal(session_factory, scenario, _fills(scenario, "0.5"))

    first, gate, first_session = await _hold_the_lock_with_a_booking(session_factory, proposal)
    second = asyncio.create_task(_a_second_approval(session_factory, proposal.id, unlocked=True))
    try:
        await asyncio.wait({second}, timeout=_BOUNDED_WAIT_SECONDS)
        assert not await _waits_on_the_row_lock(engine)
    finally:
        gate.release.set()
        await asyncio.gather(first, second, return_exceptions=True)
        await first_session.__aexit__(None, None, None)
