"""The notice of a reconciled close [DB] (manual-trading MT.5a, S6, owner approval L12).

When the system closes, by itself, a position the venue closed outside it, the user whose
allocation it was gets ONE quiet NOTICE per allocation: the position on the pair was closed at
the exchange outside the system, and the close was recorded at an estimated price. The admin
gets nothing from it.

The wire is unchanged: no key is added to an item. The notice is
``event=RECONCILED_CLOSE``, ``reason=RECONCILED_CLOSE``, ``occurred_at`` the instant the flat
venue was first observed, ``exit_price`` the estimated price, ``side`` the direction of the
position that was closed, no ``pnl`` (an estimate is not a result), and
``detail={"price_source": "candle" | "mark"}``.

Symbols: the opening fill is TradingView's ``STXUSDT.P``, the close is the market key
``STXUSDT``, and the feed answers the market key.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.execution.domain.execution_attempt import (
    ExecutionAttempt,
    ExecutionCause,
    ExecutionOrigin,
    ExecutionStatus,
)
from strategy_manager.execution.domain.order import OrderSide
from strategy_manager.execution.infrastructure.repository import (
    SqlAlchemyExecutionAttemptRepository,
)
from tests.identity_auth import ADMIN_HEADERS, OTHER_HEADERS
from tests.notifications.test_notifications_router import (
    ITEM_KEYS,
    _api,
    _get,
    _ids,
    _unseen,
)
from tests.owner import OWNER_ID, ensure_pool, seed_other_user
from tests.performance.infrastructure.test_allocation_fills_source import (
    BYBIT,
    _fill,
    _record,
    _seed_allocation,
)
from tests.performance.infrastructure.test_performance_router import _strategy

pytestmark = pytest.mark.integration

FIRST_SEEN = datetime(2026, 11, 29, 2, 34, 56, tzinfo=UTC)
OPENED = datetime(2026, 11, 28, 20, 0, 0, tzinfo=UTC)


@pytest.fixture
async def client(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    async with _api(pg_session_factory) as api:
        yield api


async def _reconciled_close(
    factory: async_sessionmaker[AsyncSession],
    *,
    source: str = "candle",
    side: str = "SELL",
    cause: ExecutionCause = ExecutionCause.RECONCILED,
    fill_id: str | None = None,
    price: str = "0.4633",
    user_id: UUID = OWNER_ID,
) -> tuple[UUID, UUID]:
    """An allocation of ``user_id`` opened as ``STXUSDT.P`` and closed as ``STXUSDT`` by an
    attempt of ``cause`` and one ledger row. Returns ``(allocation_id, closing_attempt_id)``."""
    strategy_id = await _strategy(factory, BYBIT)
    if user_id != OWNER_ID:
        async with factory() as session:
            await ensure_pool(session, ("bybit", "usdt-m", "USDT"), user_id=user_id)
            await session.commit()
    _, allocation_id, opening_attempt = await _seed_allocation(
        factory, pool=BYBIT, strategy_id=strategy_id, user_id=user_id
    )
    opened_by = "BUY" if side == "SELL" else "SELL"
    closing_attempt = uuid4()
    async with factory() as session:
        await SqlAlchemyExecutionAttemptRepository(session).insert(
            user_id,
            ExecutionAttempt(
                id=closing_attempt,
                reservation_id=None,
                closes_allocation_id=allocation_id,
                exchange="bybit",
                venue="usdt-m",
                settlement_currency="USDT",
                symbol="STXUSDT",
                side=OrderSide(side),
                quantity=Decimal("1"),
                quote_amount=None,
                leverage=None,
                status=ExecutionStatus.FILLED,
                origin=ExecutionOrigin.VENUE,
                cause=cause,
                client_order_id=f"reconciled-{closing_attempt}#1",
            ),
        )
        await session.commit()
    marker = fill_id or f"reconciled-{source}-{uuid4()}"
    await _record(
        factory,
        _fill(
            strategy_id=strategy_id,
            allocation_id=allocation_id,
            attempt_id=opening_attempt,
            side=opened_by,
            quantity="1",
            price="0.4500",
            symbol="STXUSDT.P",
            filled_at=OPENED,
            user_id=user_id,
        ),
        _fill(
            strategy_id=strategy_id,
            allocation_id=allocation_id,
            attempt_id=closing_attempt,
            side=side,
            quantity="1",
            price=price,
            symbol="STXUSDT",
            filled_at=FIRST_SEEN,
            fill_id=marker,
            user_id=user_id,
        ),
    )
    return allocation_id, closing_attempt


def _notices(body: dict[str, object]) -> list[dict[str, object]]:
    return [i for i in body["items"] if i["event"] == "RECONCILED_CLOSE"]  # type: ignore[index, union-attr]


async def test_the_owner_of_the_allocation_gets_one_quiet_notice_of_the_estimated_close(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, attempt = await _reconciled_close(pg_session_factory)

    [item] = _notices(await _get(client, headers=OTHER_HEADERS))

    assert set(item) == ITEM_KEYS
    assert item["id"] == f"reconciled:{attempt}"
    assert (item["kind"], item["event"], item["reason"]) == (
        "NOTICE",
        "RECONCILED_CLOSE",
        "RECONCILED_CLOSE",
    )
    assert (item["exchange"], item["venue"], item["currency"]) == ("bybit", "usdt-m", "USDT")
    assert item["pair"] == "STXUSDT"
    assert item["side"] == "LONG"
    assert item["strategy_id"] is not None and item["strategy_name"] is not None
    assert Decimal(str(item["exit_price"])) == Decimal("0.4633")
    assert item["pnl"] is None and item["entry_price"] is None and item["leverage"] is None
    assert item["rehearsal"] is False and item["close_cause"] is None
    assert item["detail"] == {"price_source": "candle"}
    assert datetime.fromisoformat(str(item["occurred_at"])) == FIRST_SEEN


async def test_a_close_priced_by_the_current_mark_says_so(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _reconciled_close(pg_session_factory, source="mark")

    [item] = _notices(await _get(client, headers=OTHER_HEADERS))

    assert item["detail"] == {"price_source": "mark"}


async def test_the_closing_side_tells_the_direction_of_the_position_that_was_closed(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _reconciled_close(pg_session_factory, side="BUY")

    [item] = _notices(await _get(client, headers=OTHER_HEADERS))

    assert item["side"] == "SHORT"


async def test_it_is_listed_under_notice_and_counted_in_unseen(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, attempt = await _reconciled_close(pg_session_factory)

    notices = await _get(client, headers=OTHER_HEADERS, kind="NOTICE")

    assert f"reconciled:{attempt}" in _ids(notices)
    unseen = await _unseen(client, datetime(2026, 1, 1, tzinfo=UTC), headers=OTHER_HEADERS)
    assert "NOTICE" in unseen


async def test_a_booking_of_a_close_done_by_hand_is_no_reconciled_close_notice(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _reconciled_close(pg_session_factory, cause=ExecutionCause.MANUAL, fill_id="VF-1")

    assert _notices(await _get(client, headers=OTHER_HEADERS)) == []


async def test_another_users_close_is_never_in_this_feed(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with pg_session_factory() as session:
        stranger = await seed_other_user(session)
        await session.commit()
    await _reconciled_close(pg_session_factory, user_id=stranger)

    assert _notices(await _get(client, headers=OTHER_HEADERS)) == []


async def test_the_admin_who_is_the_allocations_owner_gets_it_as_a_user_and_no_discrepancy(
    client: AsyncClient, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, attempt = await _reconciled_close(pg_session_factory)

    everything = await _get(client, headers=ADMIN_HEADERS)
    only_discrepancies = await _get(client, headers=ADMIN_HEADERS, kind="DISCREPANCY")

    assert f"reconciled:{attempt}" in _ids(everything)
    assert only_discrepancies == {"items": [], "next_cursor": None}
