"""``BingxVenueFillReader``: one market's fills in a window, under the market spelling
reconciliation compares, with the very fill id an order's own settle books.

Each test crosses the symbol boundary with a different spelling per side: the reader is
asked for ``SOLUSDT.P`` (the alert's), the fake client is asked for and answers in BingX's
``SOL-USDT``, and the fills come back as ``SOLUSDT``.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from strategy_manager.execution.infrastructure.bingx_futures_exchange import to_domain_fill
from strategy_manager.reconciliation.application.ports import VenueFill, VenueFillReadError
from strategy_manager.reconciliation.infrastructure.bingx_venue_fill_reader import (
    BingxVenueFillReader,
)
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.trade_client import BingxFill

POOL = ("bingx", "usdt-m", "USDT")
START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2026, 12, 2, 0, 0, 0, 500000, tzinfo=UTC)
START_MS = 1796083200000
END_MS = 1796169600500
FILLED_MS = 1796100000123


def _fill(
    order_id: str = "1234567890123456789",
    *,
    side: str = "SELL",
    quantity: str = "0.05",
    fee: str = "0.001345",
) -> BingxFill:
    return BingxFill(
        order_id=order_id,
        symbol="SOL-USDT",
        side=side,
        price=Decimal("53.809"),
        quantity=Decimal(quantity),
        fee=Decimal(fee),
        fee_currency="USDT",
        filled_ms=FILLED_MS,
    )


class FakeBingxClient:
    def __init__(
        self, fills: list[BingxFill] | None = None, raises: Exception | None = None
    ) -> None:
        self._fills = fills or []
        self._raises = raises
        self.calls: list[tuple[str, int, int]] = []

    async def fills_in_window(self, symbol: str, *, start_ms: int, end_ms: int) -> list[BingxFill]:
        self.calls.append((symbol, start_ms, end_ms))
        if self._raises is not None:
            raise self._raises
        return self._fills


def _reader(client: FakeBingxClient) -> BingxVenueFillReader:
    return BingxVenueFillReader(client)  # type: ignore[arg-type]


def test_it_serves_the_bingx_usdt_m_pool() -> None:
    assert BingxVenueFillReader.exchange == "bingx"
    assert BingxVenueFillReader.venues == frozenset({"usdt-m"})


async def test_the_market_is_asked_in_bingx_spelling_and_answered_in_the_bare_one() -> None:
    client = FakeBingxClient([_fill()])

    fills = await _reader(client).fills_in_window(POOL, "SOLUSDT.P", START, END)

    assert client.calls == [("SOL-USDT", START_MS, END_MS)]
    assert fills == [
        VenueFill(
            exchange_fill_id="1234567890123456789:1796100000123:0.05:53.809",
            exchange_order_id="1234567890123456789",
            symbol="SOLUSDT",
            side="SELL",
            quantity=Decimal("0.05"),
            price=Decimal("53.809"),
            fee=Decimal("0.001345"),
            fee_currency="USDT",
            filled_at=datetime(2026, 12, 1, 4, 40, 0, 123000, tzinfo=UTC),
        )
    ]


async def test_a_fill_is_booked_under_the_id_the_adapters_own_settle_books() -> None:
    """D5: BingX gives no fill id, so both sides build it the same way, or one fill booked by
    settle and again by reconciliation would be two."""
    fill = _fill()

    read = await _reader(FakeBingxClient([fill])).fills_in_window(POOL, "SOLUSDT", START, END)

    assert [venue.exchange_fill_id for venue in read] == [to_domain_fill(fill).exchange_fill_id]


async def test_every_fill_of_the_market_is_reported_whatever_its_order() -> None:
    client = FakeBingxClient([_fill("1"), _fill("2", side="BUY", quantity="0.02")])

    fills = await _reader(client).fills_in_window(POOL, "SOLUSDT", START, END)

    assert [(fill.exchange_order_id, fill.side, fill.quantity) for fill in fills] == [
        ("1", "SELL", Decimal("0.05")),
        ("2", "BUY", Decimal("0.02")),
    ]


async def test_another_settlement_currency_is_refused_before_asking() -> None:
    client = FakeBingxClient([_fill()])

    with pytest.raises(VenueFillReadError, match="USDC"):
        await _reader(client).fills_in_window(("bingx", "usdt-m", "USDC"), "SOLUSDC", START, END)

    assert client.calls == []


async def test_a_symbol_that_is_not_a_usdt_market_is_refused_before_asking() -> None:
    client = FakeBingxClient([_fill()])

    with pytest.raises(VenueFillReadError, match="SOLEUR"):
        await _reader(client).fills_in_window(POOL, "SOLEUR", START, END)

    assert client.calls == []


@pytest.mark.parametrize(
    "failure",
    [
        BingxApiError("GET /openApi/swap/v2/trade/allFillOrders returned 100 fills, cut short"),
        ValueError("the fills window must run forward and span at most 7 days"),
    ],
)
async def test_a_failed_or_refused_read_is_the_one_error_a_booking_sweep_may_swallow(
    failure: Exception,
) -> None:
    with pytest.raises(VenueFillReadError, match="BingX"):
        await _reader(FakeBingxClient(raises=failure)).fills_in_window(POOL, "SOLUSDT", START, END)


async def test_a_side_that_is_not_buy_or_sell_is_refused() -> None:
    client = FakeBingxClient([_fill(side="CLOSE")])

    with pytest.raises(VenueFillReadError, match="CLOSE"):
        await _reader(client).fills_in_window(POOL, "SOLUSDT", START, END)


@pytest.mark.parametrize("quantity", ["0", "-0.05"])
async def test_a_non_positive_quantity_is_refused(quantity: str) -> None:
    client = FakeBingxClient([_fill(quantity=quantity)])

    with pytest.raises(VenueFillReadError, match="quantity"):
        await _reader(client).fills_in_window(POOL, "SOLUSDT", START, END)
