"""``SqlAlchemyTouchedMarkets`` against real PostgreSQL [DB] (manual-trading S3,
MT.2): did this system ever act, for THIS user, on the discrepancy's pool and
market?

**Binding testing lesson.** A symbol has three spellings. The discrepancy is
stored under the venue's bare market key (``STXUSDT``), an execution attempt
under the signal's spelling (``STXUSDT.P``) and a ledger fill under Pionex's
(``STXUSDT_PERP``); the query must see through all three.
"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.execution.domain.fill import REHEARSAL_FILL_ID_PREFIX
from strategy_manager.ledger.infrastructure.models import LedgerEntryRow  # noqa: F401
from strategy_manager.reconciliation.application.ports import DiscrepancyRecord
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyKind, DiscrepancyStatus
from strategy_manager.reconciliation.infrastructure.touched_markets import (
    SqlAlchemyTouchedMarkets,
)
from tests.owner import OWNER_ID, seed_other_user
from tests.reconciliation.infrastructure.touch_support import BYBIT
from tests.reconciliation.infrastructure.touch_support import seed_attempt as _attempt

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
T0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


def _row(
    *,
    user_id: UUID = OWNER_ID,
    market: tuple[str, str, str] = BYBIT,
    symbol: str = "STXUSDT",
) -> DiscrepancyRecord:
    exchange, venue, currency = market
    return DiscrepancyRecord(
        id=uuid4(),
        user_id=user_id,
        exchange=exchange,
        venue=venue,
        settlement_currency=currency,
        symbol=symbol,
        kind=DiscrepancyKind.NO_MATCHING_ALLOCATION,
        venue_net_base=Decimal("1"),
        ledger_net_base=Decimal("0"),
        open_allocation_ids=(),
        consecutive_scans=2,
        status=DiscrepancyStatus.CONFIRMED,
        first_observed_at=T0,
        last_observed_at=T0,
        confirmed_at=T0,
        resolved_at=None,
        first_scan_id=uuid4(),
        last_scan_id=uuid4(),
        resolved_by_scan_id=None,
    )


async def _touched(factory: Factory, *rows: DiscrepancyRecord) -> frozenset[UUID]:
    async with factory() as session:
        return await SqlAlchemyTouchedMarkets(session).touched(rows)


async def _anchor(factory: Factory, user_id: UUID) -> tuple[UUID, UUID, UUID]:
    """What a ledger fill hangs from: an attempt on ANOTHER market (``ZZZUSDT``), so
    that the attempt never decides the market under test."""
    return await _attempt(factory, user_id, symbol="ZZZUSDT")


async def _fill(
    factory: Factory,
    user_id: UUID,
    ids: tuple[UUID, UUID, UUID],
    *,
    market: tuple[str, str, str] = BYBIT,
    symbol: str = "STXUSDT_PERP",
    rehearsal: bool = False,
) -> None:
    strategy_id, allocation_id, attempt_id = ids
    exchange, venue, currency = market
    fill_id = f"{REHEARSAL_FILL_ID_PREFIX if rehearsal else 'F-'}{uuid4()}"
    async with factory() as session:
        session.add(
            LedgerEntryRow(
                user_id=user_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                execution_attempt_id=attempt_id,
                exchange=exchange,
                venue=venue,
                settlement_currency=currency,
                symbol=symbol,
                side="BUY",
                quantity=Decimal("1"),
                price=Decimal("100"),
                fee=Decimal("0"),
                fee_currency=currency,
                notional=Decimal("100"),
                exchange_order_id=f"EX-{uuid4()}",
                exchange_fill_id=fill_id,
                filled_at=T0,
                usd_rate_at_fill=Decimal("1"),
            )
        )
        await session.commit()


async def test_a_market_nothing_ever_acted_on_is_untouched(pg_session_factory: Factory) -> None:
    await _anchor(pg_session_factory, OWNER_ID)

    assert await _touched(pg_session_factory, _row()) == frozenset()


async def test_nothing_to_ask_is_an_empty_answer(pg_session_factory: Factory) -> None:
    assert await _touched(pg_session_factory) == frozenset()


@pytest.mark.parametrize(
    "status", ["PENDING", "SUBMITTED", "FILLED", "FAILED", "REJECTED", "CANCELLED"]
)
async def test_an_execution_attempt_of_any_status_touches_the_market(
    pg_session_factory: Factory, status: str
) -> None:
    await _attempt(pg_session_factory, OWNER_ID, status=status)
    row = _row()

    assert await _touched(pg_session_factory, row) == frozenset({row.id})


async def test_a_live_fill_touches_the_market_with_no_attempt_on_it(
    pg_session_factory: Factory,
) -> None:
    ids = await _anchor(pg_session_factory, OWNER_ID)
    await _fill(pg_session_factory, OWNER_ID, ids, symbol="STXUSDT_PERP")
    row = _row()

    assert await _touched(pg_session_factory, row) == frozenset({row.id})


async def test_a_rehearsal_fill_alone_does_not_touch_the_market(
    pg_session_factory: Factory,
) -> None:
    ids = await _anchor(pg_session_factory, OWNER_ID)
    await _fill(pg_session_factory, OWNER_ID, ids, symbol="STXUSDT_PERP", rehearsal=True)

    assert await _touched(pg_session_factory, _row()) == frozenset()


async def test_another_users_attempt_and_fill_do_not_touch_this_users_market(
    pg_session_factory: Factory,
) -> None:
    async with pg_session_factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    await _attempt(pg_session_factory, other)
    ids = await _anchor(pg_session_factory, other)
    await _fill(pg_session_factory, other, ids)

    mine, theirs = _row(), _row(user_id=other)

    assert await _touched(pg_session_factory, mine, theirs) == frozenset({theirs.id})


@pytest.mark.parametrize(
    "other_market",
    [
        ("binance", "usdt-m", "USDT"),
        ("bybit", "spot", "USDT"),
        ("bybit", "usdt-m", "USDC"),
    ],
)
async def test_another_exchange_venue_or_currency_does_not_touch_the_market(
    pg_session_factory: Factory, other_market: tuple[str, str, str]
) -> None:
    await _attempt(pg_session_factory, OWNER_ID, market=other_market)
    ids = await _anchor(pg_session_factory, OWNER_ID)
    await _fill(pg_session_factory, OWNER_ID, ids, market=other_market)

    assert await _touched(pg_session_factory, _row()) == frozenset()


async def test_another_symbol_does_not_touch_the_market(pg_session_factory: Factory) -> None:
    await _attempt(pg_session_factory, OWNER_ID, symbol="STXUSDC.P")
    ids = await _anchor(pg_session_factory, OWNER_ID)
    await _fill(pg_session_factory, OWNER_ID, ids, symbol="AAAUSDT")

    assert await _touched(pg_session_factory, _row()) == frozenset()


@pytest.mark.parametrize("attempt_symbol", ["STXUSDT", "STXUSDT.P", "STXUSDT_PERP", "stxusdt.p"])
async def test_an_attempt_matches_the_market_in_every_spelling(
    pg_session_factory: Factory, attempt_symbol: str
) -> None:
    await _attempt(pg_session_factory, OWNER_ID, symbol=attempt_symbol)
    row = _row(symbol="STXUSDT")

    assert await _touched(pg_session_factory, row) == frozenset({row.id})


@pytest.mark.parametrize("fill_symbol", ["STXUSDT", "STXUSDT.P", "STXUSDT_PERP"])
async def test_a_fill_matches_the_market_in_every_spelling(
    pg_session_factory: Factory, fill_symbol: str
) -> None:
    ids = await _anchor(pg_session_factory, OWNER_ID)
    await _fill(pg_session_factory, OWNER_ID, ids, symbol=fill_symbol)
    row = _row(symbol="STXUSDT")

    assert await _touched(pg_session_factory, row) == frozenset({row.id})


async def test_one_read_answers_for_many_rows_each_on_its_own(
    pg_session_factory: Factory,
) -> None:
    async with pg_session_factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    await _attempt(pg_session_factory, OWNER_ID, symbol="STXUSDT.P")
    ids = await _anchor(pg_session_factory, other)
    await _fill(pg_session_factory, other, ids, symbol="SOLUSDT_PERP")

    owner_stx = _row(symbol="STXUSDT")
    owner_sol = _row(symbol="SOLUSDT")
    other_sol = _row(user_id=other, symbol="SOLUSDT")
    other_stx = _row(user_id=other, symbol="STXUSDT")

    touched = await _touched(pg_session_factory, owner_stx, owner_sol, other_sol, other_stx)

    assert touched == frozenset({owner_stx.id, other_sol.id})
