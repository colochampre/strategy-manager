"""The BingX fired-stop fill link check (bingx BX.7), against scripted answers: no credential.

Live, a fired stop was two ``STOP_MARKET`` orders, both ``FILLED``: the resting one, which
holds no fill, and the one that executed, which holds it. ``allOrders`` listed the executed
one, whose ``triggerOrderId`` named the resting one. The adapter reads the resting stop by its
id and its fills by its ``triggerOrderId``, so the check passes when the two orders name each
other and exactly one of them holds the whole executed quantity.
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


class Venue:
    """By default, what BX.7 read live: ``allOrders`` lists the executed order, which holds
    the fill, and its ``triggerOrderId`` names the resting stop, which names it back."""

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
        self.rows = (
            {
                RESTING_ID: _stop_row(RESTING_ID, trigger=EXECUTED_ID),
                EXECUTED_ID: _stop_row(EXECUTED_ID, trigger=RESTING_ID),
            }
            if rows is None
            else rows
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


async def test_the_live_shape_passes_the_executed_order_listed_holding_the_fill() -> None:
    venue = Venue()

    code, out = await _run(venue)

    assert code == 0
    assert "1 fired stop(s)" in out
    assert "this order holds 1 fill(s): 0.04 of the 0.04 it executed" in out
    assert (
        "its triggerOrderId names an order: type=STOP_MARKET side=SELL status=FILLED "
        "reduceOnly=True" in out
    )
    assert "that order holds 0 fill(s): 0" in out
    assert "the two orders name each other: yes" in out
    assert "the whole fill is held by: this order" in out
    assert "PASS trigger link" in out
    assert ("order", RESTING_ID) in venue.calls
    _assert_no_full_id(out)


async def test_the_resting_stop_listed_instead_passes_the_same_way() -> None:
    venue = Venue(orders={"orders": [_stop_row(RESTING_ID, trigger=EXECUTED_ID)]})

    code, out = await _run(venue)

    assert code == 0
    assert "this order holds 0 fill(s): 0 of the 0.04 it executed" in out
    assert "that order holds 1 fill(s): 0.04" in out
    assert "the whole fill is held by: the order its triggerOrderId names" in out
    assert "PASS trigger link" in out


async def test_the_orders_and_fills_are_read_over_the_hours_asked() -> None:
    venue = Venue()

    await _run(venue, hours=6)

    assert ("orders", NOW - 6 * HOUR_MS, NOW) in venue.calls
    assert ("fills", NOW - 6 * HOUR_MS, NOW) in venue.calls


async def test_a_bare_list_of_orders_is_read_as_well() -> None:
    venue = Venue(orders=[_opening_row(), _stop_row(EXECUTED_ID, trigger=RESTING_ID)])

    code, out = await _run(venue)

    assert code == 0
    assert "PASS trigger link" in out


async def test_orders_that_do_not_name_each_other_fail() -> None:
    venue = Venue(
        rows={
            RESTING_ID: _stop_row(RESTING_ID, trigger=OTHER_ID),
            EXECUTED_ID: _stop_row(EXECUTED_ID, trigger=RESTING_ID),
        }
    )

    code, out = await _run(venue)

    assert code == 1
    assert "the two orders name each other: no" in out
    assert "FAIL trigger link" in out
    _assert_no_full_id(out)


async def test_a_fill_held_by_neither_order_fails() -> None:
    venue = Venue(fills=[_fill(OTHER_ID, "SELL", "0.04", "55.905")])

    code, out = await _run(venue)

    assert code == 1
    assert "the whole fill is held by: neither alone" in out
    assert "FAIL trigger link" in out


async def test_a_fill_split_between_the_two_orders_fails() -> None:
    venue = Venue(
        fills=[
            _fill(EXECUTED_ID, "SELL", "0.02", "55.905"),
            _fill(RESTING_ID, "SELL", "0.02", "55.905"),
        ]
    )

    code, out = await _run(venue)

    assert code == 1
    assert "the whole fill is held by: neither alone" in out


async def test_an_order_holding_only_part_of_the_quantity_fails() -> None:
    venue = Venue(fills=[_fill(EXECUTED_ID, "SELL", "0.02", "55.905")])

    code, out = await _run(venue)

    assert code == 1
    assert "0.02 of the 0.04 it executed" in out
    assert "FAIL trigger link" in out


async def test_a_fired_stop_naming_no_order_fails_whether_absent_or_zero() -> None:
    for trigger in ("", 0, "0", None):
        venue = Venue(orders={"orders": [_stop_row(EXECUTED_ID, trigger=trigger)]})

        code, out = await _run(venue)

        assert code == 1
        assert "it names no triggerOrderId" in out
        assert not [call for call in venue.calls if call[0] == "order"]


async def test_a_named_order_that_cannot_be_read_fails() -> None:
    venue = Venue(rows={})

    code, out = await _run(venue)

    assert code == 1
    assert "cannot be read: LookupError" in out
    assert "FAIL trigger link" in out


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
    assert "UNSETTLED trigger link" in out


async def test_hours_out_of_bounds_are_refused_before_any_read() -> None:
    for hours in (0, 168):
        venue = Venue()

        code, out = await _run(venue, hours=hours)

        assert code == 1
        assert "--hours" in out
        assert venue.calls == []
