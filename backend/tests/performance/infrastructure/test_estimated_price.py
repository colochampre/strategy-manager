"""``estimated_price`` [DB] (manual-trading MT.5a, S6): the read models say which fills, and so
which trades, were booked by the system at an ESTIMATED price, told by the ``reconciled-``
prefix on the fill id (the way ``rehearsal`` is told by ``fake-fill-``).

A reconciled fill is a LIVE fill: it is in the live groups, never a rehearsal one, and it counts
for PnL. The flag only says that its price is the mark of a minute, not a real fill's.

Symbols follow the project's three spellings: ``STXUSDT.P`` opens, ``STXUSDT`` closes.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.execution.domain.fill import (
    RECONCILED_FILL_ID_PREFIX,
    REHEARSAL_FILL_ID_PREFIX,
)
from strategy_manager.performance.domain.closed_trade import FillGroup
from strategy_manager.performance.domain.derive_trade import derive_trade
from strategy_manager.performance.domain.operation import OperationFill
from strategy_manager.performance.infrastructure.allocation_fills_source import (
    SqlAlchemyAllocationFillsSource,
)
from strategy_manager.performance.infrastructure.operation_fills_source import (
    SqlAlchemyOperationFillsSource,
)
from tests.identity_auth import ADMIN_HEADERS
from tests.owner import OWNER_ID
from tests.performance.infrastructure.test_allocation_fills_source import (
    BYBIT,
    _fill,
    _record,
    _seed_allocation,
)
from tests.performance.infrastructure.test_performance_router import (  # noqa: F401
    _app,
    _json,
    _signed_in,
    _strategy,
)

pytestmark = pytest.mark.integration

CLOSED_AT = datetime(2026, 9, 21, 12, 0, 0, tzinfo=UTC)
ESTIMATED = f"{RECONCILED_FILL_ID_PREFIX}candle-{uuid4()}"


@pytest.fixture
async def client(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=_app(pg_session_factory)), base_url="http://test"
    ) as api:
        yield api


async def _closed(
    factory: async_sessionmaker[AsyncSession],
    strategy_id: UUID,
    *,
    close_fill_id: str | None = None,
    open_fill_id: str | None = None,
) -> UUID:
    """One closed long of ``strategy_id``: opened as ``STXUSDT.P``, closed as ``STXUSDT``."""
    _, allocation_id, attempt_id = await _seed_allocation(
        factory, pool=BYBIT, strategy_id=strategy_id
    )
    await _record(
        factory,
        _fill(
            strategy_id=strategy_id,
            allocation_id=allocation_id,
            attempt_id=attempt_id,
            side="BUY",
            quantity="1",
            price="100",
            symbol="STXUSDT.P",
            filled_at=CLOSED_AT - timedelta(hours=1),
            fill_id=open_fill_id,
        ),
        _fill(
            strategy_id=strategy_id,
            allocation_id=allocation_id,
            attempt_id=attempt_id,
            side="SELL",
            quantity="1",
            price="110",
            symbol="STXUSDT",
            filled_at=CLOSED_AT,
            fill_id=close_fill_id,
        ),
    )
    return allocation_id


def _group(*, estimated: bool, side: str) -> FillGroup:
    return FillGroup(
        allocation_id=UUID(int=1),
        strategy_id=UUID(int=2),
        exchange="bybit",
        venue="usdt-m",
        settlement_currency="USDT",
        symbol="STXUSDT",
        side=side,
        fee_currency="USDT",
        quantity=Decimal("1"),
        notional=Decimal("100"),
        fee=Decimal("0"),
        first_filled_at=CLOSED_AT,
        last_filled_at=CLOSED_AT,
        pool_total_at_open=None,
        rehearsal=False,
        estimated_price=estimated,
    )


# --- the domain ---------------------------------------------------------------------------


def test_a_trade_with_any_estimated_leg_is_an_estimated_trade() -> None:
    trade = derive_trade([_group(estimated=False, side="BUY"), _group(estimated=True, side="SELL")])

    assert trade is not None and trade.estimated_price is True


def test_a_trade_of_real_fills_alone_is_not() -> None:
    trade = derive_trade(
        [_group(estimated=False, side="BUY"), _group(estimated=False, side="SELL")]
    )

    assert trade is not None and trade.estimated_price is False


# --- the ledger sources --------------------------------------------------------------------


async def test_the_fills_source_flags_the_estimated_group_and_keeps_it_live(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _strategy(pg_session_factory, BYBIT)
    allocation_id = await _closed(pg_session_factory, strategy_id, close_fill_id=ESTIMATED)

    async with pg_session_factory() as session:
        fills = await SqlAlchemyAllocationFillsSource(session).pool_fills(OWNER_ID, BYBIT)

    mine = {g.side: g for g in fills.groups if g.allocation_id == allocation_id}
    assert (mine["BUY"].estimated_price, mine["SELL"].estimated_price) == (False, True)
    assert not mine["SELL"].rehearsal
    assert allocation_id not in {g.allocation_id for g in fills.rehearsal_groups}


async def test_the_operation_fills_source_flags_the_estimated_fill(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    strategy_id = await _strategy(pg_session_factory, BYBIT)
    allocation_id = await _closed(pg_session_factory, strategy_id, close_fill_id=ESTIMATED)

    async with pg_session_factory() as session:
        fills: list[OperationFill] = list(
            await SqlAlchemyOperationFillsSource(session).operation_fills(
                OWNER_ID, strategy_id, allocation_id, 10
            )
        )

    assert [(f.side, f.estimated_price, f.rehearsal) for f in fills] == [
        ("BUY", False, False),
        ("SELL", True, False),
    ]


# --- the wire ------------------------------------------------------------------------------


async def test_a_trade_the_system_closed_at_an_estimate_says_so_on_both_trade_lists(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    strategy_id = await _strategy(pg_session_factory, BYBIT)
    estimated = await _closed(pg_session_factory, strategy_id, close_fill_id=ESTIMATED)
    real = await _closed(pg_session_factory, strategy_id)

    mine = await client.get("/api/performance/trades", headers=ADMIN_HEADERS)
    strategys = await client.get(
        f"/api/performance/strategies/{strategy_id}/trades", headers=ADMIN_HEADERS
    )

    for response in (mine, strategys):
        assert response.status_code == 200, response.text
        flags: dict[str, Any] = {
            t["allocation_id"]: t["estimated_price"] for t in _json(response)["trades"]
        }
        assert flags[str(estimated)] is True
        assert flags[str(real)] is False


async def test_a_rehearsal_trade_is_never_an_estimated_one(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    strategy_id = await _strategy(pg_session_factory, BYBIT)
    rehearsal = await _closed(
        pg_session_factory,
        strategy_id,
        open_fill_id=f"{REHEARSAL_FILL_ID_PREFIX}{uuid4()}",
        close_fill_id=f"{REHEARSAL_FILL_ID_PREFIX}{uuid4()}",
    )

    response = await client.get(
        f"/api/performance/strategies/{strategy_id}/trades",
        headers=ADMIN_HEADERS,
        params={"include_rehearsal": "true"},
    )

    assert response.status_code == 200, response.text
    [trade] = [t for t in _json(response)["trades"] if t["allocation_id"] == str(rehearsal)]
    assert (trade["rehearsal"], trade["estimated_price"]) == (True, False)
