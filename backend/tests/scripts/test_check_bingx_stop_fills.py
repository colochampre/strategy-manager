"""The BingX fired-stop fill link check (bingx BX.7), against scripted answers: no credential.

What BX.7 read live: a fired stop is two ``STOP_MARKET`` orders, both ``FILLED``. The resting
stop, the one the adapter records, holds no fill, and its own ``triggerOrderId`` names ANOTHER
order. The order it created holds the fill and names the resting stop as its
``triggerOrderId``; ``allOrders`` lists that one. The adapter finds it by that link, so the
check passes when exactly one listed order names the resting stop and holds its whole
executed quantity.
"""

from decimal import Decimal
from typing import Any

from check_bingx_stop_fills import run_link_check

from strategy_manager.shared.infrastructure.bingx.trade_client import BingxFill

NOW = 1_766_000_000_000
HOUR_MS = 3_600_000
RESTING_ID = "1999000000000000001"
EXECUTED_ID = "1999000000000000002"
OPENING_ID = "1999000000000000003"
OTHER_ID = "1999000000000000004"


def _stop_row(
    order_id: str, *, trigger: Any, status: str = "FILLED", executed: str = "0.04"
) -> dict[str, Any]:
    return {
        "orderId": order_id,
        "symbol": "SOL-USDT",
        "type": "STOP_MARKET",
        "side": "SELL",
        "status": status,
        "reduceOnly": True,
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
        "symbol": "SOL-USDT",
        "type": "MARKET",
        "side": "BUY",
        "status": "FILLED",
        "executedQty": "0.04",
        "avgPrice": "55.977",
        "triggerOrderId": 0,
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


def _live_fills() -> list[BingxFill]:
    return [
        _fill(OPENING_ID, "BUY", "0.04", "55.977"),
        _fill(EXECUTED_ID, "SELL", "0.04", "55.905"),
    ]


def _live_rows() -> dict[str, dict[str, Any]]:
    return {
        RESTING_ID: _stop_row(RESTING_ID, trigger=OPENING_ID),
        EXECUTED_ID: _stop_row(EXECUTED_ID, trigger=RESTING_ID),
        OPENING_ID: _opening_row(),
    }


class Venue:
    """By default, what BX.7 read live (see the module docstring)."""

    def __init__(
        self,
        *,
        orders: Any = None,
        fills: list[BingxFill] | None = None,
        rows: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.orders_answer = (
            {"orders": [_opening_row(), _stop_row(EXECUTED_ID, trigger=RESTING_ID)]}
            if orders is None
            else orders
        )
        self.fills_answer = _live_fills() if fills is None else fills
        self.rows = _live_rows() if rows is None else rows
        self.calls: list[tuple[Any, ...]] = []

    async def orders(self, start_ms: int, end_ms: int) -> Any:
        self.calls.append(("orders", start_ms, end_ms))
        return self.orders_answer

    async def fills(self, start_ms: int, end_ms: int) -> list[BingxFill]:
        self.calls.append(("fills", start_ms, end_ms))
        return list(self.fills_answer)

    async def order_row(self, order_id: str) -> Any:
        self.calls.append(("order", order_id))
        if order_id not in self.rows:
            raise LookupError("no such order")
        return {"order": self.rows[order_id]}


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
    for ident in (RESTING_ID, EXECUTED_ID, OPENING_ID, OTHER_ID):
        assert ident not in out


async def test_the_live_shape_passes_one_order_naming_the_stop_holds_its_whole_fill() -> None:
    venue = Venue()

    code, out = await _run(venue)

    assert code == 0
    assert "1 fired stop(s)" in out
    assert "its own order id holds 0 fill(s)" in out
    assert "its own triggerOrderId names: MARKET BUY FILLED, holding 1 fill(s)" in out
    assert "orders naming it as their trigger: 1" in out
    assert "that order holds 1 fill(s): 0.04 of the 0.04 the stop executed" in out
    assert "PASS created order" in out
    assert ("order", RESTING_ID) in venue.calls
    _assert_no_full_id(out)


async def test_the_resting_stop_listed_too_is_checked_once() -> None:
    venue = Venue(
        orders={
            "orders": [
                _opening_row(),
                _stop_row(RESTING_ID, trigger=OPENING_ID),
                _stop_row(EXECUTED_ID, trigger=RESTING_ID),
            ]
        }
    )

    code, out = await _run(venue)

    assert code == 0
    assert "1 fired stop(s)" in out
    assert out.count("orders naming it as their trigger") == 1
    assert "PASS created order" in out


async def test_the_orders_and_fills_are_read_over_the_hours_asked() -> None:
    venue = Venue()

    await _run(venue, hours=6)

    assert ("orders", NOW - 6 * HOUR_MS, NOW) in venue.calls
    assert ("fills", NOW - 6 * HOUR_MS, NOW) in venue.calls


async def test_a_bare_list_of_orders_is_read_as_well() -> None:
    venue = Venue(orders=[_opening_row(), _stop_row(EXECUTED_ID, trigger=RESTING_ID)])

    code, out = await _run(venue)

    assert code == 0
    assert "PASS created order" in out


async def test_a_resting_stop_no_listed_order_names_fails() -> None:
    venue = Venue(orders={"orders": [_opening_row(), _stop_row(RESTING_ID, trigger=OPENING_ID)]})

    code, out = await _run(venue)

    assert code == 1
    assert "orders naming it as their trigger: 0" in out
    assert "FAIL created order" in out
    _assert_no_full_id(out)


async def test_two_orders_naming_the_resting_stop_fail() -> None:
    venue = Venue(
        orders={
            "orders": [
                _stop_row(EXECUTED_ID, trigger=RESTING_ID),
                _stop_row(OTHER_ID, trigger=RESTING_ID, executed="0"),
            ]
        }
    )

    code, out = await _run(venue)

    assert code == 1
    assert "orders naming it as their trigger: 2" in out
    assert "FAIL created order" in out


async def test_a_created_order_holding_only_part_of_the_quantity_fails() -> None:
    venue = Venue(fills=[_fill(EXECUTED_ID, "SELL", "0.02", "55.905")])

    code, out = await _run(venue)

    assert code == 1
    assert "that order holds 1 fill(s): 0.02 of the 0.04 the stop executed" in out
    assert "FAIL created order" in out


async def test_a_resting_stop_holding_fills_of_its_own_fails() -> None:
    # The adapter would book only the created order's fills and miss these.
    venue = Venue(
        orders={"orders": [_stop_row(RESTING_ID, trigger=OPENING_ID)]},
        fills=[_fill(RESTING_ID, "SELL", "0.04", "55.905")],
    )

    code, out = await _run(venue)

    assert code == 1
    assert "FAIL created order" in out


async def test_a_listed_order_holding_a_fill_and_naming_no_trigger_fails() -> None:
    for trigger in ("", 0, "0", None):
        venue = Venue(orders={"orders": [_stop_row(EXECUTED_ID, trigger=trigger)]})

        code, out = await _run(venue)

        assert code == 1
        assert "holds fills but names no triggerOrderId" in out
        assert "FAIL created order" in out


async def test_a_resting_stop_that_cannot_be_read_fails() -> None:
    venue = Venue(rows={})

    code, out = await _run(venue)

    assert code == 1
    assert "cannot be read: LookupError" in out
    assert "FAIL created order" in out


async def test_what_the_stops_own_trigger_names_is_read_when_not_listed() -> None:
    rows = _live_rows()
    rows[RESTING_ID] = _stop_row(RESTING_ID, trigger=OTHER_ID)
    rows[OTHER_ID] = {**_opening_row(), "orderId": OTHER_ID, "type": "LIMIT"}
    venue = Venue(rows=rows)

    code, out = await _run(venue)

    assert code == 0
    assert "its own triggerOrderId names: LIMIT BUY FILLED, holding 0 fill(s)" in out
    assert ("order", OTHER_ID) in venue.calls
    _assert_no_full_id(out)


async def test_no_fired_stop_in_the_window_is_unsettled() -> None:
    venue = Venue(
        orders={
            "orders": [
                _opening_row(),
                _stop_row(EXECUTED_ID, trigger=RESTING_ID, status="CANCELLED"),
            ]
        }
    )

    code, out = await _run(venue)

    assert code == 2
    assert "0 fired stop(s)" in out
    assert "UNSETTLED created order" in out


async def test_hours_out_of_bounds_are_refused_before_any_read() -> None:
    for hours in (0, 168):
        venue = Venue()

        code, out = await _run(venue, hours=hours)

        assert code == 1
        assert "--hours" in out
        assert venue.calls == []
