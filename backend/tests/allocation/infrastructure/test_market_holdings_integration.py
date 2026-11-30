"""Manual-trading MT.4 (S5) against real PostgreSQL: ``SqlAlchemyMarketHoldings`` reads
what the opening's user holds on the opening's market, and ``AllocateCapital`` refuses
an opening opposite to another strategy's position while it holds the pool lock.

Every market is written in a different spelling on each side (``STXUSDT.P`` on the
opening, ``STXUSDT`` on a fill, ``STXUSDT_PERP`` on another signal), as a symbol that
crosses a module boundary must be.

**The lock test is deterministic.** "The allocation waits" is ``not task.done()``
plus a NOT-granted advisory lock on this pool's exact key in ``pg_locks``; nothing
relies on ``sleep`` as a barrier.
"""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.accounts.application.pool_balance_adapter import PoolBalanceAdapter
from strategy_manager.accounts.infrastructure.pool_status_adapter import SqlAlchemyPoolStatus
from strategy_manager.allocation.application.allocate_capital import (
    AllocateCapital,
    AllocationResult,
)
from strategy_manager.allocation.domain.opposite_position import HeldSide
from strategy_manager.allocation.infrastructure.advisory_lock import PgAdvisoryLockAdapter
from strategy_manager.allocation.infrastructure.market_holdings import SqlAlchemyMarketHoldings
from strategy_manager.allocation.infrastructure.repository import (
    SqlAlchemyReservationRepository,
)
from strategy_manager.execution.domain.fill import REHEARSAL_FILL_ID_PREFIX
from strategy_manager.ledger.domain.ledger_entry import LedgerEntry
from strategy_manager.ledger.infrastructure.repository import SqlAlchemyLedgerRepository
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.signals.infrastructure.models import SignalRow
from strategy_manager.strategies.application.policy_adapter import StrategyPolicyAdapter
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter
from strategy_manager.strategies.infrastructure.repository import SqlAlchemyStrategyRepository
from tests.accounts.application.test_allocate_pool_disabled_integration import (
    _allocation_is_queued_on_the_pool_lock,
)
from tests.accounts.application.test_delete_credential_integration import (
    _POOL_CONFIG,
    WAIT_SECONDS,
    FixedClock,
    _allocate_command,
    _balance_source,
    _reservation_count,
    _store_key,
    _strategy,
)
from tests.accounts.pool_seed import NOW, POOL, seed_execution_attempt
from tests.allocation.fakes import (
    ActiveSubscription,
    AnyKeyTrades,
    FixedUserMode,
    RecordingSkipRecorder,
)
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import OWNER_ID, seed_other_user, seed_reservation_row

pytestmark = pytest.mark.integration

OTHER_POOL = ("pionex", "spot", "USDT")
SAME_EXCHANGE_OTHER_VENUE = ("bybit", "spot", "USDT")
OTHER_EXCHANGE_SAME_VENUE = ("binance", "usdt-m", "USDT")


@pytest.fixture
async def factory(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
) -> async_sessionmaker[AsyncSession]:
    """The test database with no credential rows left by another test."""
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE exchange_credentials CASCADE"))
        await session.commit()
    return pg_session_factory


async def _signal(
    factory: async_sessionmaker[AsyncSession], strategy_id: UUID, symbol: str, size: str
) -> UUID:
    signal_id = uuid4()
    async with factory() as session:
        session.add(
            SignalRow(
                id=signal_id,
                strategy_id=strategy_id,
                idempotency_key=f"k-{signal_id}",
                raw_payload={},
                action="buy" if Decimal(size) > 0 else "sell",
                contracts=Decimal("1"),
                position_size=Decimal(size),
                price=Decimal("1"),
                symbol=symbol,
                signal_type=str(strategy_id),
            )
        )
        await session.commit()
    return signal_id


async def _reservation(
    factory: async_sessionmaker[AsyncSession],
    strategy_id: UUID,
    symbol: str,
    size: str,
    *,
    status: str,
    mode: str = "LIVE",
    pool: tuple[str, str, str] = POOL,
    user_id: UUID = OWNER_ID,
) -> UUID:
    reservation_id = uuid4()
    signal_id = await _signal(factory, strategy_id, symbol, size)
    async with factory() as session:
        await seed_reservation_row(
            session,
            reservation_id=reservation_id,
            strategy_id=strategy_id,
            signal_id=signal_id,
            market=pool,
            status=status,
            expires_at=NOW,
            user_id=user_id,
            mode=mode,
        )
        await session.commit()
    return reservation_id


async def _fill(
    factory: async_sessionmaker[AsyncSession],
    strategy_id: UUID,
    allocation_id: UUID,
    symbol: str,
    side: str,
    quantity: str = "1",
    *,
    closing: bool = False,
    fill_prefix: str = "fill-",
    pool: tuple[str, str, str] = POOL,
    user_id: UUID = OWNER_ID,
) -> None:
    exchange, venue, currency = pool
    attempt_id = uuid4()
    await seed_execution_attempt(
        factory,
        attempt_id=attempt_id,
        reservation_id=None if closing else allocation_id,
        closes_allocation_id=allocation_id if closing else None,
        exchange=exchange,
        venue=venue,
        settlement_currency=currency,
        symbol=symbol,
        status="FILLED",
        exchange_order_id=f"ord-{attempt_id}",
    )
    async with factory() as session:
        await SqlAlchemyLedgerRepository(session).insert(
            LedgerEntry(
                id=uuid4(),
                user_id=user_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                execution_attempt_id=attempt_id,
                exchange=exchange,
                venue=venue,
                settlement_currency=currency,
                symbol=symbol,
                side=side,
                quantity=Decimal(quantity),
                price=Decimal("1"),
                fee=Decimal("0"),
                fee_currency=currency,
                notional=Decimal(quantity),
                exchange_order_id=f"ord-{attempt_id}",
                exchange_fill_id=f"{fill_prefix}{attempt_id}",
                filled_at=NOW,
                usd_rate_at_fill=Decimal("1"),
            )
        )
        await session.commit()


async def _position(
    factory: async_sessionmaker[AsyncSession],
    strategy_id: UUID,
    symbol: str,
    side: str,
    *,
    fill_prefix: str = "fill-",
    pool: tuple[str, str, str] = POOL,
    user_id: UUID = OWNER_ID,
) -> UUID:
    """A FILLED reservation and one fill on ``side``: an allocation open on ``symbol``."""
    allocation_id = await _reservation(
        factory, strategy_id, symbol, "1" if side == "BUY" else "-1", status="FILLED",
        pool=pool, user_id=user_id,
    )
    await _fill(
        factory, strategy_id, allocation_id, symbol, side,
        fill_prefix=fill_prefix, pool=pool, user_id=user_id,
    )
    return allocation_id


async def _read(factory: async_sessionmaker[AsyncSession], signal_id: UUID) -> tuple[
    str, bool, set[HeldSide]
]:
    async with factory() as session:
        market = await SqlAlchemyMarketHoldings(session).opening_market(
            OWNER_ID, *POOL, signal_id
        )
    return market.symbol, market.long, set(market.holdings)


async def test_the_opening_and_every_live_holding_on_its_market_are_read_in_any_spelling(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    opening, filled, in_flight, submitted = (
        await _strategy(factory),
        await _strategy(factory),
        await _strategy(factory),
        await _strategy(factory),
    )
    signal_id = await _signal(factory, opening, "STXUSDT.P", "2")
    await _position(factory, filled, "STXUSDT", "SELL")
    await _reservation(factory, in_flight, "STXUSDT_PERP", "-1", status="PENDING")
    await _reservation(factory, submitted, "stxusdt", "3", status="SUBMITTED")

    symbol, long, holdings = await _read(factory, signal_id)

    assert symbol == "STXUSDT.P"
    assert long is True
    assert holdings == {
        HeldSide(filled, long=False),
        HeldSide(in_flight, long=False),
        HeldSide(submitted, long=True),
    }


async def test_a_short_opening_reads_as_short(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    signal_id = await _signal(factory, await _strategy(factory), "STXUSDT.P", "-1")

    _symbol, long, holdings = await _read(factory, signal_id)

    assert long is False
    assert holdings == set()


async def test_what_is_not_a_live_position_on_this_market_of_this_user_is_not_read(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    opening, strategy = await _strategy(factory), await _strategy(factory)
    signal_id = await _signal(factory, opening, "STXUSDT.P", "1")

    # Closed: a SELL then a BUY on one allocation net to zero.
    closed = await _position(factory, strategy, "STXUSDT", "SELL")
    await _fill(factory, strategy, closed, "STXUSDT.P", "BUY", closing=True)
    # Rehearsal fills, a simulated book that never reaches a venue.
    await _position(factory, strategy, "STXUSDT", "SELL", fill_prefix=REHEARSAL_FILL_ID_PREFIX)
    # Reservations that are not in flight, or not LIVE.
    for status in ("FILLED", "RELEASED", "EXPIRED"):
        await _reservation(factory, strategy, "STXUSDT", "-1", status=status)
    await _reservation(factory, strategy, "STXUSDT", "-1", status="PENDING", mode="SIMULATION")
    # Another market, another pool, another user.
    await _position(factory, strategy, "ETHUSDT", "SELL")
    await _reservation(factory, strategy, "ETHUSDT.P", "-1", status="PENDING")
    for pool in (OTHER_POOL, SAME_EXCHANGE_OTHER_VENUE, OTHER_EXCHANGE_SAME_VENUE):
        await _position(factory, strategy, "STXUSDT", "SELL", pool=pool)
        await _reservation(factory, strategy, "STXUSDT", "-1", status="PENDING", pool=pool)
    async with factory() as session:
        other_user = await seed_other_user(session)
        await session.commit()
    await _position(factory, strategy, "STXUSDT", "SELL", user_id=other_user)
    await _reservation(factory, strategy, "STXUSDT", "-1", status="PENDING", user_id=other_user)

    _symbol, _long, holdings = await _read(factory, signal_id)

    assert holdings == set()


async def test_a_signal_that_does_not_exist_fails_loudly(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(InvariantViolation, match="does not exist"):
        await _read(factory, uuid4())


class _Allocation:
    """One ``AllocateCapital`` run on its own session with the real adapter, as a task."""

    def __init__(
        self, factory: async_sessionmaker[AsyncSession], strategy_id: UUID, signal_id: UUID
    ) -> None:
        self.recorder = RecordingSkipRecorder()
        self._factory = factory
        self._strategy_id = strategy_id
        self._signal_id = signal_id
        self.result: AllocationResult | None = None
        self.task: asyncio.Task[None] = asyncio.create_task(self._run())

    async def _run(self) -> None:
        async with self._factory() as session:
            use_case = AllocateCapital(
                strategy_policy=StrategyPolicyAdapter(SqlAlchemyStrategyRepository(session)),
                pool_balance=PoolBalanceAdapter(_POOL_CONFIG, _balance_source()),
                lock=PgAdvisoryLockAdapter(session),
                reservations=SqlAlchemyReservationRepository(session),
                commit=session,
                clock=FixedClock(),  # type: ignore[arg-type]
                reservation_ttl_seconds=30,
                skip_recorder=self.recorder,
                pool_status=SqlAlchemyPoolStatus(session),
                user_mode=FixedUserMode(),
                trade_capability=AnyKeyTrades(),
                subscription_state=ActiveSubscription(),
                market_holdings=SqlAlchemyMarketHoldings(session),
            )
            command = await _allocate_command(self._factory, self._signal_id, self._strategy_id)
            self.result = await use_case.allocate(command)


async def _race(
    factory: async_sessionmaker[AsyncSession], first_size: str, first_symbol: str = "STXUSDT.P"
) -> tuple[_Allocation, UUID]:
    """Actor A holds the pool lock and, inside it, writes a LIVE PENDING reservation
    on ``first_symbol`` (``first_size`` gives its side), as an opening that got the lock
    first. B, another strategy's long on ``STXUSDT``, must queue on the lock, then
    decide once A commits."""
    await _store_key(factory)
    first, second = await _strategy(factory, enabled=True), await _strategy(factory, enabled=True)
    first_signal = await _signal(factory, first, first_symbol, first_size)
    second_signal = await _signal(factory, second, "STXUSDT", "1")

    async with factory() as held:
        await PoolLockAdapter(held).acquire(OWNER_ID, *POOL)
        await seed_reservation_row(
            held,
            reservation_id=uuid4(),
            strategy_id=first,
            signal_id=first_signal,
            market=POOL,
            status="PENDING",
            expires_at=NOW,
        )
        allocation = _Allocation(factory, second, second_signal)
        await _allocation_is_queued_on_the_pool_lock(factory, allocation.task)
        assert allocation.result is None
        await held.commit()

    await asyncio.wait_for(allocation.task, WAIT_SECONDS)
    return allocation, second


async def test_an_opening_that_waited_for_an_opposite_one_is_refused_and_reserves_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    allocation, second = await _race(factory, first_size="-1")

    result = allocation.result
    assert result is not None
    assert result.outcome.value == "SKIP"
    assert result.skip_reason == "OPPOSITE_POSITION_HELD"
    assert result.reservation_id is None
    assert await _reservation_count(factory, second) == 0
    assert [call[1] for call in allocation.recorder.calls] == ["OPPOSITE_POSITION_HELD"]


async def test_an_opening_that_waited_for_one_on_the_same_side_is_refused_and_reserves_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """MT.6 (S8): the same race, A on the same side."""
    allocation, second = await _race(factory, first_size="1")

    result = allocation.result
    assert result is not None
    assert result.outcome.value == "SKIP"
    assert result.skip_reason == "SAME_SIDE_POSITION_HELD"
    assert result.reservation_id is None
    assert await _reservation_count(factory, second) == 0
    assert [call[1] for call in allocation.recorder.calls] == ["SAME_SIDE_POSITION_HELD"]


async def test_the_same_race_on_another_market_reserves(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """Control: identical harness, A on another market. B queues the same way and then
    reserves, so the refusals above are caused by the market alone."""
    allocation, second = await _race(factory, first_size="1", first_symbol="SOLUSDT.P")

    assert allocation.result is not None
    assert allocation.result.skip_reason is None
    assert allocation.result.reservation_id is not None
    assert await _reservation_count(factory, second) == 1
    assert allocation.recorder.calls == []
