"""``SqlAlchemyFaultSigns`` against real PostgreSQL [DB] (manual-trading S7, MT.5b):
does a discrepancy carry a sign of a system fault, an execution attempt of ITS user on
its pool and market in ``SUBMITTED`` or ``FAILED``, created in the 7 days up to and
including the row's first observation?

**Binding testing lesson.** A symbol has three spellings. The discrepancy is stored
under the venue's bare market key (``STXUSDT``) and an execution attempt under the
signal's spelling (``STXUSDT.P``); the query must see through all of them.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.reconciliation.application.ports import DiscrepancyRecord
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyKind, DiscrepancyStatus
from strategy_manager.reconciliation.infrastructure.fault_signs import SqlAlchemyFaultSigns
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
    first_observed_at: datetime = T0,
    kind: DiscrepancyKind = DiscrepancyKind.NO_MATCHING_ALLOCATION,
) -> DiscrepancyRecord:
    exchange, venue, currency = market
    return DiscrepancyRecord(
        id=uuid4(),
        user_id=user_id,
        exchange=exchange,
        venue=venue,
        settlement_currency=currency,
        symbol=symbol,
        kind=kind,
        venue_net_base=Decimal("1"),
        ledger_net_base=Decimal("0"),
        open_allocation_ids=(),
        consecutive_scans=2,
        status=DiscrepancyStatus.CONFIRMED,
        first_observed_at=first_observed_at,
        last_observed_at=first_observed_at,
        confirmed_at=first_observed_at,
        resolved_at=None,
        first_scan_id=uuid4(),
        last_scan_id=uuid4(),
        resolved_by_scan_id=None,
    )


async def _signs(factory: Factory, *rows: DiscrepancyRecord) -> frozenset[UUID]:
    async with factory() as session:
        return await SqlAlchemyFaultSigns(session).fault_signs(rows)


async def test_a_market_with_no_attempt_carries_no_sign(pg_session_factory: Factory) -> None:
    await _attempt(pg_session_factory, OWNER_ID, symbol="ZZZUSDT.P", created_at=T0)

    assert await _signs(pg_session_factory, _row()) == frozenset()


async def test_nothing_to_ask_is_an_empty_answer(pg_session_factory: Factory) -> None:
    assert await _signs(pg_session_factory) == frozenset()


@pytest.mark.parametrize("status", ["SUBMITTED", "FAILED"])
@pytest.mark.parametrize(
    "kind", [DiscrepancyKind.NO_MATCHING_ALLOCATION, DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE]
)
async def test_a_submitted_or_failed_attempt_on_the_market_is_a_sign(
    pg_session_factory: Factory, status: str, kind: DiscrepancyKind
) -> None:
    await _attempt(
        pg_session_factory, OWNER_ID, status=status, created_at=T0 - timedelta(hours=1)
    )
    row = _row(kind=kind)

    assert await _signs(pg_session_factory, row) == frozenset({row.id})


@pytest.mark.parametrize("status", ["FILLED", "ABORTED_EXPIRED", "PENDING"])
async def test_an_attempt_in_any_other_status_is_no_sign(
    pg_session_factory: Factory, status: str
) -> None:
    await _attempt(
        pg_session_factory, OWNER_ID, status=status, created_at=T0 - timedelta(hours=1)
    )

    assert await _signs(pg_session_factory, _row()) == frozenset()


@pytest.mark.parametrize(
    ("created_at", "is_sign"),
    [
        (T0, True),
        (T0 - timedelta(days=6, hours=23, minutes=59), True),
        (T0 - timedelta(days=7), True),
        (T0 - timedelta(days=7, seconds=1), False),
        (T0 - timedelta(days=30), False),
        (T0 + timedelta(seconds=1), False),
        (T0 + timedelta(hours=3), False),
    ],
    ids=[
        "at-the-first-observation",
        "just-inside-seven-days",
        "exactly-seven-days",
        "just-before-seven-days",
        "a-month-before",
        "just-after-the-first-observation",
        "hours-after-the-first-observation",
    ],
)
async def test_the_window_runs_seven_days_up_to_and_including_the_first_observation(
    pg_session_factory: Factory, created_at: datetime, is_sign: bool
) -> None:
    await _attempt(pg_session_factory, OWNER_ID, created_at=created_at)
    row = _row()

    expected = frozenset({row.id}) if is_sign else frozenset()
    assert await _signs(pg_session_factory, row) == expected


async def test_each_row_is_read_against_its_own_first_observation(
    pg_session_factory: Factory,
) -> None:
    await _attempt(pg_session_factory, OWNER_ID, created_at=T0 - timedelta(days=8))
    late = _row(first_observed_at=T0)
    early = _row(first_observed_at=T0 - timedelta(days=2))

    assert await _signs(pg_session_factory, late, early) == frozenset({early.id})


async def test_another_users_attempt_is_no_sign_for_this_user(
    pg_session_factory: Factory,
) -> None:
    async with pg_session_factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    await _attempt(pg_session_factory, other, created_at=T0 - timedelta(hours=1))

    mine, theirs = _row(), _row(user_id=other)

    assert await _signs(pg_session_factory, mine, theirs) == frozenset({theirs.id})


@pytest.mark.parametrize(
    "other_market",
    [
        ("binance", "usdt-m", "USDT"),
        ("bybit", "spot", "USDT"),
        ("bybit", "usdt-m", "USDC"),
    ],
)
async def test_another_exchange_venue_or_currency_is_no_sign(
    pg_session_factory: Factory, other_market: tuple[str, str, str]
) -> None:
    await _attempt(
        pg_session_factory, OWNER_ID, market=other_market, created_at=T0 - timedelta(hours=1)
    )

    assert await _signs(pg_session_factory, _row()) == frozenset()


async def test_another_symbol_is_no_sign(pg_session_factory: Factory) -> None:
    await _attempt(pg_session_factory, OWNER_ID, symbol="STXUSDC.P", created_at=T0)

    assert await _signs(pg_session_factory, _row()) == frozenset()


@pytest.mark.parametrize("attempt_symbol", ["STXUSDT", "STXUSDT.P", "STXUSDT_PERP", "stxusdt.p"])
async def test_an_attempt_matches_the_market_in_every_spelling(
    pg_session_factory: Factory, attempt_symbol: str
) -> None:
    await _attempt(
        pg_session_factory, OWNER_ID, symbol=attempt_symbol, created_at=T0 - timedelta(hours=1)
    )
    row = _row(symbol="STXUSDT")

    assert await _signs(pg_session_factory, row) == frozenset({row.id})


async def test_one_read_answers_for_many_rows_each_on_its_own(
    pg_session_factory: Factory,
) -> None:
    async with pg_session_factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    await _attempt(
        pg_session_factory, OWNER_ID, symbol="STXUSDT.P", created_at=T0 - timedelta(hours=2)
    )
    await _attempt(
        pg_session_factory,
        other,
        symbol="SOLUSDT_PERP",
        status="FAILED",
        created_at=T0 - timedelta(days=3),
    )

    owner_stx = _row(symbol="STXUSDT")
    owner_sol = _row(symbol="SOLUSDT")
    other_sol = _row(user_id=other, symbol="SOLUSDT")
    other_stx = _row(user_id=other, symbol="STXUSDT")

    signs = await _signs(pg_session_factory, owner_stx, owner_sol, other_sol, other_stx)

    assert signs == frozenset({owner_stx.id, other_sol.id})
