"""Tier B, manual-trading MT.5a (S6): a flat futures venue that no real fill could book is
closed in the ledger by the system itself, on real PostgreSQL.

A CONFIRMED ``ATTRIBUTABLE_FULL_CLOSE`` still unbooked one hour after it was confirmed, with
no stop resting and no proposal covering it, is closed inside the user's pool lock: the venue
is read again and must still be flat, the ledger is read again and must still hold exactly what
the discrepancy saw. Then each open allocation gets one VENUE attempt (cause ``RECONCILED``)
and one ledger row at the mark price of the minute the flat venue was first observed.

Symbols follow the project's three spellings: the ledger holds ``STX<id>USDT.P``, the
discrepancy row and the price source use the market key ``STX<id>USDT``, the venue reader here
answers positions in its own bare spelling and the resting stop is TradingView's. Only the
clock, the USD rate, the venue position reader, the public price source and the resting-stop
list are fakes; the pool lock, the writer, the ledger and the nets are the production ones.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from strategy_manager.allocation.domain.lock_key import LockKey
from strategy_manager.allocation.infrastructure.advisory_lock import PgAdvisoryLockAdapter
from strategy_manager.reconciliation.application.ports import (
    ClosePriceReadError,
    PoolKey,
    VenuePositionReadError,
)
from strategy_manager.reconciliation.application.reconciled_close import (
    ReconciledClose,
    ReconciledCloseResult,
)
from strategy_manager.reconciliation.domain.positions import VenuePosition
from strategy_manager.reconciliation.infrastructure.allocation_owner_adapter import (
    AllocationOwnerAdapter,
)
from strategy_manager.reconciliation.infrastructure.booking_writer import SqlAlchemyBookingWriter
from strategy_manager.reconciliation.infrastructure.proposal_coverage import (
    SqlAlchemyProposalCoverage,
)
from strategy_manager.reconciliation.infrastructure.repository import (
    SqlAlchemyDiscrepancyRepository,
)
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter
from tests.owner import OWNER_ID
from tests.reconciliation.application.auto_booking_support import (
    CONFIRMED_AT,
    FIRST_OBSERVED_AT,
    POOL,
    FixedUsdRate,
    FrozenClock,
    Scenario,
    SessionCommit,
    SharedScenario,
    insert_pending_proposal,
    real_allocation_nets,
    record_extra_fill,
    seed_shared_scenario,
    throwaway_database,
)

pytestmark = pytest.mark.integration

_LOGGER = "strategy_manager.reconciliation.application.reconciled_close"
GRACE = 3600
AT = CONFIRMED_AT + timedelta(seconds=GRACE)
CANDLE = Decimal("3.21")
MARK = Decimal("3.45")
_WAIT_SECONDS = 10.0
_BOUNDED_WAIT_SECONDS = 0.5


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    yield from throwaway_database("strategy_manager_test_reconciled_close")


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
    yield
    async with engine.begin() as conn:
        # ``ledger_entries``/``execution_attempts`` are append-only and never cleared: every
        # scenario owns random ids and a market of its own.
        await conn.execute(text("TRUNCATE reconciliation_discrepancies CASCADE"))


# --- Fakes --------------------------------------------------------------------


class FakeVenue:
    """One venue position reader (and its own registry): answers the positions it is given,
    in the venue's bare spelling. ``on_read`` runs while the answer is being read, which is
    inside the pool lock."""

    exchange = "bybit"
    venues = frozenset({"usdt-m"})

    def __init__(
        self,
        positions: Sequence[VenuePosition] = (),
        *,
        fail: bool = False,
        on_read: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.positions = list(positions)
        self.fail = fail
        self.on_read = on_read
        self.calls = 0

    async def open_positions(self, pool: PoolKey) -> list[VenuePosition]:
        self.calls += 1
        if self.on_read is not None:
            await self.on_read()
        if self.fail:
            raise VenuePositionReadError("the venue refused the read")
        return list(self.positions)

    def for_pool(self, exchange: str, venue: str) -> "FakeVenue":
        return self

    def for_user(self, user_id: UUID) -> "FakeVenue":
        return self


class NoKeyVenue:
    def for_user(self, user_id: UUID) -> None:
        return None


class FakePrices:
    def __init__(
        self,
        candle: Decimal | None = CANDLE,
        mark: Decimal | None = MARK,
    ) -> None:
        self.candle = candle
        self.mark = mark
        self.calls: list[tuple[Any, ...]] = []

    async def candle_close(self, exchange: str, market: str, minute_start: Any) -> Decimal:
        self.calls.append(("candle", exchange, market, minute_start))
        if self.candle is None:
            raise ClosePriceReadError("the candle could not be read")
        return self.candle

    async def mark_price(self, exchange: str, market: str) -> Decimal:
        self.calls.append(("mark", exchange, market))
        if self.mark is None:
            raise ClosePriceReadError("the mark price could not be read")
        return self.mark


class FakeResting:
    def __init__(self, symbols: Sequence[str] = ()) -> None:
        self.symbols = list(symbols)
        self.asked = 0

    async def resting_symbols(self, user_id: UUID, pool: PoolKey) -> list[str]:
        self.asked += 1
        return list(self.symbols)


def _build(
    session: AsyncSession,
    *,
    venue: FakeVenue | NoKeyVenue | None = None,
    prices: FakePrices | None = None,
    resting: FakeResting | None = None,
    at: Any = AT,
) -> ReconciledClose:
    return ReconciledClose(
        discrepancies=SqlAlchemyDiscrepancyRepository(session),
        coverage=SqlAlchemyProposalCoverage(session),
        resting_stops=resting or FakeResting(),
        locks=PoolLockAdapter(session),
        venue_positions=venue if venue is not None else FakeVenue(),  # type: ignore[arg-type]
        allocation_nets=real_allocation_nets(session),
        allocation_owner=AllocationOwnerAdapter(session),
        prices=prices or FakePrices(),
        usd_rates=FixedUsdRate(),  # type: ignore[arg-type]
        writer=SqlAlchemyBookingWriter(session),
        clock=FrozenClock(at),
        commit=SessionCommit(session),
        grace_seconds=GRACE,
        dry_run=False,
    )


async def _run(
    factory: async_sessionmaker[AsyncSession],
    *,
    venue: FakeVenue | NoKeyVenue | None = None,
    prices: FakePrices | None = None,
    resting: FakeResting | None = None,
    at: Any = AT,
) -> ReconciledCloseResult:
    async with factory() as session:
        result = await _build(session, venue=venue, prices=prices, resting=resting, at=at).run()
        await session.commit()
        return result


# --- Reads --------------------------------------------------------------------


async def _attempts(
    factory: async_sessionmaker[AsyncSession], allocation_ids: Sequence[UUID]
) -> list[dict[str, Any]]:
    async with factory() as session:
        rows = await session.execute(
            text(
                "SELECT closes_allocation_id, side, quantity, status, origin, cause, "
                "client_order_id, exchange_order_id, symbol, exchange, venue, "
                "settlement_currency, reservation_id, user_id "
                "FROM execution_attempts WHERE cause = 'RECONCILED' "
                "AND closes_allocation_id = ANY(:ids) ORDER BY client_order_id"
            ),
            {"ids": list(allocation_ids)},
        )
        return [dict(row._mapping) for row in rows]


async def _rows(
    factory: async_sessionmaker[AsyncSession], allocation_ids: Sequence[UUID]
) -> list[dict[str, Any]]:
    async with factory() as session:
        rows = await session.execute(
            text(
                "SELECT allocation_id, strategy_id, side, quantity, price, fee, fee_currency, "
                "notional, exchange_order_id, exchange_fill_id, filled_at, usd_rate_at_fill, "
                "symbol, user_id FROM ledger_entries WHERE allocation_id = ANY(:ids) "
                "AND exchange_fill_id LIKE 'reconciled-%' ORDER BY allocation_id"
            ),
            {"ids": list(allocation_ids)},
        )
        return [dict(row._mapping) for row in rows]


async def _nets(
    factory: async_sessionmaker[AsyncSession], scenario: SharedScenario
) -> dict[UUID, Decimal]:
    async with factory() as session:
        return dict(await real_allocation_nets(session).nets_for(OWNER_ID, POOL, scenario.market))


# --- Eligible: booked ---------------------------------------------------------


async def test_an_eligible_long_is_closed_by_a_sell_at_the_candle_close(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    [allocation] = scenario.allocation_ids
    prices = FakePrices()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, prices=prices)

    assert result.outcomes[scenario.discrepancy_id] == "CLOSED"
    [attempt] = await _attempts(session_factory, [allocation])
    assert attempt["side"] == "SELL"
    assert attempt["quantity"] == Decimal("0.5")
    assert (attempt["status"], attempt["origin"], attempt["cause"]) == (
        "FILLED",
        "VENUE",
        "RECONCILED",
    )
    assert attempt["reservation_id"] is None
    assert attempt["client_order_id"] == f"reconciled-{scenario.discrepancy_id}#1"
    assert attempt["user_id"] == OWNER_ID
    assert (attempt["exchange"], attempt["venue"], attempt["settlement_currency"]) == POOL
    [row] = await _rows(session_factory, [allocation])
    fill_id = f"reconciled-candle-{scenario.discrepancy_id}"
    assert (row["exchange_fill_id"], row["exchange_order_id"]) == (fill_id, fill_id)
    assert (row["side"], row["quantity"], row["price"]) == ("SELL", Decimal("0.5"), CANDLE)
    assert row["notional"] == Decimal("0.5") * CANDLE
    assert (row["fee"], row["fee_currency"]) == (Decimal("0"), "USDT")
    assert row["filled_at"] == FIRST_OBSERVED_AT
    assert row["usd_rate_at_fill"] == Decimal("1")
    assert row["strategy_id"] == scenario.strategy_ids[0]
    assert row["user_id"] == OWNER_ID
    assert row["symbol"] == scenario.market
    # The price came from the candle of the minute the flat venue was first observed.
    assert prices.calls == [("candle", "bybit", scenario.market, FIRST_OBSERVED_AT)]
    assert await _nets(session_factory, scenario) == {}


async def test_an_eligible_short_is_closed_by_a_buy(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.4",), sides=("SELL",))
    [allocation] = scenario.allocation_ids

    await _run(session_factory)

    [attempt] = await _attempts(session_factory, [allocation])
    [row] = await _rows(session_factory, [allocation])
    assert (attempt["side"], row["side"], row["quantity"]) == ("BUY", "BUY", Decimal("0.4"))
    assert await _nets(session_factory, scenario) == {}


async def test_two_allocations_on_the_market_are_each_closed_by_their_own_net(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))
    first, second = scenario.allocation_ids

    result = await _run(session_factory)

    assert result.closed == 1
    attempts = await _attempts(session_factory, scenario.allocation_ids)
    assert [a["client_order_id"] for a in attempts] == [
        f"reconciled-{scenario.discrepancy_id}#1",
        f"reconciled-{scenario.discrepancy_id}#2",
    ]
    assert {a["closes_allocation_id"]: a["quantity"] for a in attempts} == {
        first: scenario.nets[first],
        second: scenario.nets[second],
    }
    rows = await _rows(session_factory, scenario.allocation_ids)
    assert {r["allocation_id"]: r["quantity"] for r in rows} == scenario.nets
    assert {r["strategy_id"] for r in rows} == set(scenario.strategy_ids)
    assert await _nets(session_factory, scenario) == {}


async def test_the_close_is_logged_at_warning_with_what_a_reader_needs_and_no_secret(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.2", "0.3"))

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        await _run(session_factory)

    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    message = record.getMessage()
    assert str(scenario.discrepancy_id) in message
    assert str(OWNER_ID) in message
    assert all(str(allocation) in message for allocation in scenario.allocation_ids)
    assert scenario.market in message
    assert "bybit/usdt-m/USDT" in message
    assert "candle" in message and str(CANDLE) in message
    assert "@" not in message  # no e-mail


async def test_a_replay_books_nothing_twice(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    await _run(session_factory)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        second = await _run(session_factory)

    assert second.closed == 0
    assert second.outcomes[scenario.discrepancy_id] == "LEDGER_MOVED"
    assert len(await _attempts(session_factory, scenario.allocation_ids)) == 1
    assert len(await _rows(session_factory, scenario.allocation_ids)) == 1
    assert any("LEDGER_MOVED" in r.getMessage() for r in caplog.records)


# --- Not eligible, or not any more: nothing -----------------------------------


async def _nothing_written(
    factory: async_sessionmaker[AsyncSession], scenario: SharedScenario
) -> None:
    assert await _attempts(factory, scenario.allocation_ids) == []
    assert await _rows(factory, scenario.allocation_ids) == []
    assert await _nets(factory, scenario) == scenario.nets


async def test_before_the_grace_nothing_is_asked_and_nothing_written(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    venue, prices = FakeVenue(), FakePrices()

    result = await _run(
        session_factory, venue=venue, prices=prices, at=AT - timedelta(seconds=1)
    )

    assert result.closed == 0
    assert (venue.calls, prices.calls) == (0, [])
    await _nothing_written(session_factory, scenario)


async def test_a_resting_stop_on_the_market_keeps_it_for_the_stop_watcher(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    venue, prices = FakeVenue(), FakePrices()
    resting = FakeResting([scenario.ledger_symbol])  # TradingView's spelling

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, venue=venue, prices=prices, resting=resting)

    assert result.outcomes[scenario.discrepancy_id] == "STOP_RESTING"
    assert (venue.calls, prices.calls) == (0, [])
    await _nothing_written(session_factory, scenario)
    assert any("STOP_RESTING" in r.getMessage() for r in caplog.records)


async def test_a_resting_stop_on_another_market_does_not_hold_it(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))

    result = await _run(session_factory, resting=FakeResting(["OTHERUSDT.P"]))

    assert result.closed == 1
    assert len(await _rows(session_factory, scenario.allocation_ids)) == 1


async def test_a_pending_proposal_covers_the_discrepancy(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    await insert_pending_proposal(
        session_factory,
        Scenario(scenario.strategy_ids[0], scenario.allocation_ids[0], scenario.discrepancy_id),
    )
    venue = FakeVenue()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, venue=venue)

    assert result.outcomes[scenario.discrepancy_id] == "PROPOSAL_COVERS"
    assert venue.calls == 0
    await _nothing_written(session_factory, scenario)


async def test_an_approved_proposal_of_the_current_observation_covers_it_and_of_another_does_not(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from strategy_manager.reconciliation.infrastructure.booking_proposal_repository import (
        SqlAlchemyBookingProposalRepository,
    )

    covered = await seed_shared_scenario(session_factory, nets=("0.5",))
    stale = await seed_shared_scenario(session_factory, nets=("0.5",))
    for scenario, ledger_net in ((covered, "0.5"), (stale, "0.4")):
        proposal = await insert_pending_proposal(
            session_factory,
            Scenario(
                scenario.strategy_ids[0], scenario.allocation_ids[0], scenario.discrepancy_id
            ),
            ledger_net=ledger_net,
        )
        async with session_factory() as session:
            await SqlAlchemyBookingProposalRepository(session).mark_state(
                OWNER_ID, proposal.id, "APPROVED", AT, decided_by="system:auto-booking"
            )
            await session.commit()

    result = await _run(session_factory)

    assert result.outcomes[covered.discrepancy_id] == "PROPOSAL_COVERS"
    assert result.outcomes[stale.discrepancy_id] == "CLOSED"


async def test_the_venue_no_longer_flat_inside_the_lock_books_nothing(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    # The venue's own spelling is bare; the row's market key is the same string.
    venue = FakeVenue([VenuePosition(scenario.market, Decimal("0.5"))])
    prices = FakePrices()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, venue=venue, prices=prices)

    assert result.outcomes[scenario.discrepancy_id] == "VENUE_NOT_FLAT"
    assert venue.calls == 1
    assert prices.calls == []
    await _nothing_written(session_factory, scenario)
    assert any("VENUE_NOT_FLAT" in r.getMessage() for r in caplog.records)


async def test_a_flat_position_row_of_the_market_is_still_flat(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    venue = FakeVenue(
        [VenuePosition(scenario.market, Decimal("0")), VenuePosition("OTHERUSDT", Decimal("9"))]
    )

    result = await _run(session_factory, venue=venue)

    assert result.closed == 1


async def test_a_failed_venue_read_books_nothing_and_says_so(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, venue=FakeVenue(fail=True))

    assert result.outcomes[scenario.discrepancy_id] == "VENUE_READ_FAILED"
    await _nothing_written(session_factory, scenario)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_user_with_no_reader_books_nothing_and_says_so(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, venue=NoKeyVenue())

    assert result.outcomes[scenario.discrepancy_id] == "NO_VENUE_READER"
    await _nothing_written(session_factory, scenario)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_ledger_that_moved_since_the_scan_books_nothing(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    # The row says 0.9; the ledger holds 0.5.
    scenario = await seed_shared_scenario(
        session_factory, nets=("0.5",), discrepancy_ledger_net="0.9"
    )
    prices = FakePrices()

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        result = await _run(session_factory, prices=prices)

    assert result.outcomes[scenario.discrepancy_id] == "LEDGER_MOVED"
    assert prices.calls == []
    await _nothing_written(session_factory, scenario)
    assert any("LEDGER_MOVED" in r.getMessage() for r in caplog.records)


async def test_a_fill_that_lands_while_the_venue_is_being_read_is_seen_inside_the_lock(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))

    async def a_real_close_lands() -> None:
        await record_extra_fill(
            session_factory,
            strategy_id=scenario.strategy_ids[0],
            allocation_id=scenario.allocation_ids[0],
            side="SELL",
            quantity="0.2",
            ledger_symbol=scenario.ledger_symbol,
        )

    result = await _run(session_factory, venue=FakeVenue(on_read=a_real_close_lands))

    assert result.outcomes[scenario.discrepancy_id] == "LEDGER_MOVED"
    assert await _attempts(session_factory, scenario.allocation_ids) == []
    assert await _rows(session_factory, scenario.allocation_ids) == []


# --- The price and its record -------------------------------------------------


async def test_when_the_candle_cannot_be_read_the_current_mark_prices_it_and_the_ids_say_so(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    prices = FakePrices(candle=None)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        await _run(session_factory, prices=prices)

    [row] = await _rows(session_factory, scenario.allocation_ids)
    fill_id = f"reconciled-mark-{scenario.discrepancy_id}"
    assert (row["exchange_fill_id"], row["exchange_order_id"], row["price"]) == (
        fill_id,
        fill_id,
        MARK,
    )
    assert [call[0] for call in prices.calls] == ["candle", "mark"]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("candle" in m and "mark" in m for m in warnings)
    assert any(str(MARK) in m for m in warnings)


async def test_when_both_reads_fail_nothing_is_booked_and_the_next_run_retries(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        first = await _run(session_factory, prices=FakePrices(candle=None, mark=None))

    assert first.outcomes[scenario.discrepancy_id] == "PRICE_UNAVAILABLE"
    await _nothing_written(session_factory, scenario)
    assert [r for r in caplog.records if r.levelno == logging.WARNING]

    second = await _run(session_factory, prices=FakePrices())

    assert second.outcomes[scenario.discrepancy_id] == "CLOSED"
    assert len(await _rows(session_factory, scenario.allocation_ids)) == 1


# --- Concurrency: the pool lock -----------------------------------------------


async def _hold_pool_lock(
    factory: async_sessionmaker[AsyncSession], pool: tuple[str, str, str]
) -> tuple[AsyncSession, asyncio.Event]:
    """Session that has taken the advisory lock of ``pool`` for ``OWNER_ID`` and keeps it
    until its transaction ends. Returns it with an event set once the lock is held."""
    from strategy_manager.allocation.domain.pool_key import PoolKey as AllocationPoolKey
    from strategy_manager.shared.domain.money import Currency, Exchange, Venue

    session = factory()
    key = LockKey.from_pool_key(
        OWNER_ID,
        AllocationPoolKey(Exchange(pool[0]), Venue(pool[1]), Currency(pool[2])),
    )
    await PgAdvisoryLockAdapter(session).acquire(key)
    held = asyncio.Event()
    held.set()
    return session, held


async def test_the_close_waits_for_the_pool_lock_then_rereads_and_books_nothing_if_it_moved(
    engine: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    venue, prices = FakeVenue(), FakePrices()
    holder, _ = await _hold_pool_lock(session_factory, POOL)
    try:
        task = asyncio.create_task(_run(session_factory, venue=venue, prices=prices))
        done, _pending = await asyncio.wait({task}, timeout=_BOUNDED_WAIT_SECONDS)
        assert not task.done()
        assert not done
        # Waiting: nothing of the close is visible, and no remote read was made.
        assert (venue.calls, prices.calls) == (0, [])
        assert await _waits_on_the_advisory_lock(engine)

        # While it waits, a real close of the position lands in the ledger.
        await record_extra_fill(
            session_factory,
            strategy_id=scenario.strategy_ids[0],
            allocation_id=scenario.allocation_ids[0],
            side="SELL",
            quantity="0.5",
            ledger_symbol=scenario.ledger_symbol,
        )
        await holder.rollback()
        result = await asyncio.wait_for(task, timeout=_WAIT_SECONDS)
    finally:
        await holder.close()

    assert result.outcomes[scenario.discrepancy_id] == "LEDGER_MOVED"
    assert await _attempts(session_factory, scenario.allocation_ids) == []
    assert await _rows(session_factory, scenario.allocation_ids) == []


async def test_the_close_proceeds_when_the_lock_is_released_and_nothing_moved(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    holder, _ = await _hold_pool_lock(session_factory, POOL)
    try:
        task = asyncio.create_task(_run(session_factory))
        done, _pending = await asyncio.wait({task}, timeout=_BOUNDED_WAIT_SECONDS)
        assert not done
        await holder.rollback()
        result = await asyncio.wait_for(task, timeout=_WAIT_SECONDS)
    finally:
        await holder.close()

    assert result.outcomes[scenario.discrepancy_id] == "CLOSED"
    assert len(await _rows(session_factory, scenario.allocation_ids)) == 1


async def test_the_wait_is_for_this_pools_lock_and_no_other(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Non-vacuity: a lock on ANOTHER pool of the same user does not hold the close."""
    scenario = await seed_shared_scenario(session_factory, nets=("0.5",))
    holder, _ = await _hold_pool_lock(session_factory, ("bybit", "usdt-m", "BTC"))
    try:
        result = await asyncio.wait_for(_run(session_factory), timeout=_WAIT_SECONDS)
    finally:
        await holder.rollback()
        await holder.close()

    assert result.outcomes[scenario.discrepancy_id] == "CLOSED"


async def _waits_on_the_advisory_lock(engine: AsyncEngine) -> bool:
    """Whether some session is, right now, waiting on an advisory lock. Polls for a bounded
    time, so a slow start is not mistaken for the absence of the wait."""
    query = text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3.0
    while loop.time() < deadline:
        async with engine.connect() as conn:
            if (await conn.execute(query)).scalar_one() > 0:
                return True
        await asyncio.sleep(0.05)
    return False
