"""The BingX fired-stop fill link check (bingx BX.7), against scripted answers: no credential.

BX.7's stop probe saw a fired stop read FILLED by its own order id while its fill was booked
under another order id, and the stop's row carried a ``triggerOrderId``. This check settles
whether that field names the order holding the fired stop's fills.
"""

from decimal import Decimal
from typing import Any

from check_bingx_stop_fills import run_link_check

from strategy_manager.shared.infrastructure.bingx.trade_client import BingxFill

NOW = 1_766_000_000_000
HOUR_MS = 3_600_000
STOP_ID = "1999000000000000001"
TRIGGERED_ID = "1999000000000000002"
OPENING_ID = "1999000000000000003"
OTHER_ID = "1999000000000000004"


def _stop_row(
    *, status: str = "FILLED", trigger: str = TRIGGERED_ID, executed: str = "0.04"
) -> dict[str, Any]:
    return {
        "orderId": STOP_ID,
        "symbol": "SOL-USDT",
        "type": "STOP_MARKET",
        "side": "SELL",
        "status": status,
        "executedQty": executed,
        "avgPrice": "55.905",
        "stopPrice": "55.915",
        "workingType": "MARK_PRICE",
        "triggerOrderId": trigger,
        "clientOrderId": "",
    }


def _opening_row() -> dict[str, Any]:
    return {
        "orderId": OPENING_ID,
        "type": "MARKET",
        "side": "BUY",
        "status": "FILLED",
        "executedQty": "0.04",
        "avgPrice": "55.977",
        "triggerOrderId": "",
    }


def _fill(order_id: str, side: str, quantity: str, price: str) -> BingxFill:
    return BingxFill(
        order_id=order_id,
        symbol="SOL-USDT",
        side=side,
        price=Decimal(price),
        quantity=Decimal(quantity),
        fee=Decimal("0.001118"),
        fee_currency="USDT",
        filled_ms=NOW - HOUR_MS,
    )


class Venue:
    def __init__(
        self,
        *,
        orders: Any = None,
        fills: list[BingxFill] | None = None,
        triggered: dict[str, Any] | None = None,
    ) -> None:
        self.orders_answer = {"orders": [_opening_row(), _stop_row()]} if orders is None else orders
        self.fills_answer = (
            [
                _fill(OPENING_ID, "BUY", "0.04", "55.977"),
                _fill(TRIGGERED_ID, "SELL", "0.04", "55.905"),
            ]
            if fills is None
            else fills
        )
        self.triggered = (
            {
                "orderId": TRIGGERED_ID,
                "type": "MARKET",
                "side": "SELL",
                "status": "FILLED",
                "reduceOnly": True,
                "executedQty": "0.04",
                "mainOrderId": STOP_ID,
                "triggerOrderId": "",
            }
            if triggered is None
            else triggered
        )
        self.calls: list[tuple[Any, ...]] = []

    async def orders(self, start_ms: int, end_ms: int) -> Any:
        self.calls.append(("orders", start_ms, end_ms))
        return self.orders_answer

    async def fills(self, start_ms: int, end_ms: int) -> list[BingxFill]:
        self.calls.append(("fills", start_ms, end_ms))
        return list(self.fills_answer)

    async def order_row(self, order_id: str) -> Any:
        self.calls.append(("order", order_id))
        return {"order": self.triggered}


async def _run(venue: Venue, *, hours: int = 24) -> tuple[int, str]:
    lines: list[str] = []
    code = await run_link_check(
        orders=venue.orders,
        fills=venue.fills,
        order_row=venue.order_row,
        now_ms=NOW,
        hours=hours,
        say=lines.append,
    )
    return code, "\n".join(lines)


def _assert_no_full_id(out: str) -> None:
    for ident in (STOP_ID, TRIGGERED_ID, OPENING_ID, OTHER_ID):
        assert ident not in out


async def test_a_trigger_order_holding_the_stops_whole_fill_passes() -> None:
    venue = Venue()

    code, out = await _run(venue)

    assert code == 0
    assert "1 fired stop(s)" in out
    assert "its own order id holds 0 fill(s)" in out
    assert "triggerOrderId holds 1 fill(s): 0.04 of the 0.04 the stop executed" in out
    assert "the triggered order: type=MARKET side=SELL status=FILLED reduceOnly=True" in out
    assert "its mainOrderId is the stop's order id: yes" in out
    assert "PASS trigger link" in out
    _assert_no_full_id(out)


async def test_the_orders_and_fills_are_read_over_the_hours_asked() -> None:
    venue = Venue()

    await _run(venue, hours=6)

    assert ("orders", NOW - 6 * HOUR_MS, NOW) in venue.calls
    assert ("fills", NOW - 6 * HOUR_MS, NOW) in venue.calls
    assert ("order", TRIGGERED_ID) in venue.calls


async def test_a_bare_list_of_orders_is_read_as_well() -> None:
    venue = Venue(orders=[_opening_row(), _stop_row()])

    code, out = await _run(venue)

    assert code == 0
    assert "PASS trigger link" in out


async def test_a_trigger_naming_an_order_without_the_fill_fails() -> None:
    venue = Venue(fills=[_fill(OTHER_ID, "SELL", "0.04", "55.905")])

    code, out = await _run(venue)

    assert code == 1
    assert "triggerOrderId holds 0 fill(s): 0 of the 0.04 the stop executed" in out
    assert "FAIL trigger link" in out
    _assert_no_full_id(out)


async def test_a_trigger_holding_only_part_of_the_stops_quantity_fails() -> None:
    venue = Venue(fills=[_fill(TRIGGERED_ID, "SELL", "0.02", "55.905")])

    code, out = await _run(venue)

    assert code == 1
    assert "0.02 of the 0.04 the stop executed" in out
    assert "FAIL trigger link" in out


async def test_a_fired_stop_with_no_trigger_order_id_fails() -> None:
    venue = Venue(orders={"orders": [_stop_row(trigger="")]})

    code, out = await _run(venue)

    assert code == 1
    assert "names no triggerOrderId" in out
    assert "FAIL trigger link" in out
    assert not [call for call in venue.calls if call[0] == "order"]


async def test_no_fired_stop_in_the_window_is_unsettled() -> None:
    venue = Venue(orders={"orders": [_opening_row(), _stop_row(status="CANCELLED")]})

    code, out = await _run(venue)

    assert code == 2
    assert "0 fired stop(s)" in out
    assert "UNSETTLED trigger link" in out


async def test_hours_out_of_bounds_are_refused_before_any_read() -> None:
    for hours in (0, 168):
        venue = Venue()

        code, out = await _run(venue, hours=hours)

        assert code == 1
        assert "--hours" in out
        assert venue.calls == []
