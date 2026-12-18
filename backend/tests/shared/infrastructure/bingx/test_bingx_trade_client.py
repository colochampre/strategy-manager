"""The BingX trade client: contract, mark, positions, modes, orders, lookups, fills.

Payload shapes follow what the live probes recorded (BX.1, BX.5 in
``openspec/changes/bingx/tasks.md``), reduced to the fields read; values are made up.
A fake transport answers each call with the next queued answer and keeps the exact call, so
each test asserts the request that was made. The wire encoding of a JSON value is the
transport's and signer's own tests.
"""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.factory import trade_client
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    FILL_WINDOW_ROW_CAP,
    MAX_FILL_WINDOW_MS,
    BingxFill,
    BingxLeverage,
    BingxOpenOrder,
    BingxOrder,
    BingxPlacedOrder,
    BingxPosition,
    BingxTradeClient,
)

SYMBOL = "SOL-USDT"
OWN = "0f8fad5b-d9cb-469f-a165-70867728950e"
CLOSE_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
CREDENTIALS = BingxCredentials(api_key="FAKE-KEY", api_secret="FAKE-SECRET")


class FakeTransport:
    """Answers each call with the next queued answer; an exception is raised instead."""

    def __init__(self, *answers: Any) -> None:
        self._answers = list(answers)
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def _next(self, kind: str, path: str, params: Mapping[str, str] | None) -> Any:
        self.calls.append((kind, path, dict(params or {})))
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        return self._next("GET", path, params)

    async def get_public(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        return self._next("PUBLIC", path, params)

    async def post(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        return self._next("POST", path, params)


def _client(*answers: Any) -> tuple[BingxTradeClient, FakeTransport]:
    transport = FakeTransport(*answers)
    return BingxTradeClient(transport), transport


def _contract_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": SYMBOL,
        "asset": "SOL",
        "currency": "USDT",
        "size": "1",
        "quantityPrecision": 2,
        "pricePrecision": 3,
        "tradeMinQuantity": 0.04,
        "tradeMinUSDT": 2,
        "status": 1,
        "apiStateOpen": "true",
    }
    row.update(overrides)
    return row


def _position_row(amount: str = "0.05", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": SYMBOL,
        "positionSide": "SHORT",
        "positionAmt": amount,
        "isolated": True,
        "leverage": 2,
        "avgPrice": "53.809",
    }
    row.update(overrides)
    return row


def _order_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": SYMBOL,
        "orderId": 1234567890123456789,
        "clientOrderId": OWN,
        "status": "FILLED",
        "side": "SELL",
        "positionSide": "BOTH",
        "executedQty": "0.05",
        "avgPrice": "53.809",
    }
    row.update(overrides)
    return row


def _stop_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": SYMBOL,
        "orderId": 1234567890123456790,
        "clientOrderId": "",
        "type": "STOP_MARKET",
        "side": "BUY",
        "positionSide": "BOTH",
        "stopPrice": "69.950",
        "workingType": "MARK_PRICE",
    }
    row.update(overrides)
    return row


def _fill_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "orderId": "1234567890123456789",
        "symbol": SYMBOL,
        "side": "SELL",
        "price": "53.809",
        "volume": "0.05",
        "commission": "-0.001345",
        "currency": "USDT",
        "filledTm": "2026-12-16T09:30:15.123+0000",
        "clientOrderId": "",
    }
    row.update(overrides)
    return row


# --- reads -----------------------------------------------------------------------------


async def test_contract_reads_the_public_catalogue_row_of_the_symbol() -> None:
    client, transport = _client([_contract_row(symbol="BTC-USDT"), _contract_row()])

    contract = await client.contract(SYMBOL)

    assert transport.calls == [("PUBLIC", "/openApi/swap/v2/quote/contracts", {"symbol": SYMBOL})]
    assert contract.symbol == SYMBOL
    assert contract.quantity_precision == 2


async def test_a_symbol_the_catalogue_does_not_list_is_an_error() -> None:
    client, _ = _client([_contract_row(symbol="BTC-USDT")])

    with pytest.raises(BingxApiError, match="does not list"):
        await client.contract(SYMBOL)


async def test_a_catalogue_that_is_not_a_list_is_an_error() -> None:
    client, _ = _client({"symbol": SYMBOL})

    with pytest.raises(BingxApiError, match="no list"):
        await client.contract(SYMBOL)


@pytest.mark.parametrize(
    "answer", [{"symbol": SYMBOL, "markPrice": "53.785"}, [{"markPrice": "53.785"}]]
)
async def test_mark_price_reads_the_public_premium_index(answer: Any) -> None:
    client, transport = _client(answer)

    mark = await client.mark_price(SYMBOL)

    assert transport.calls == [
        ("PUBLIC", "/openApi/swap/v2/quote/premiumIndex", {"symbol": SYMBOL})
    ]
    assert mark == Decimal("53.785")


@pytest.mark.parametrize("value", [None, "", "abc", "0", "-1", "NaN"])
async def test_an_unusable_mark_price_is_an_error(value: Any) -> None:
    client, _ = _client({"markPrice": value})

    with pytest.raises(BingxApiError, match="markPrice"):
        await client.mark_price(SYMBOL)


async def test_a_one_way_short_reads_its_side_from_position_side_with_a_positive_amount() -> None:
    client, transport = _client([_position_row()])

    held = await client.positions(SYMBOL)

    assert transport.calls == [("GET", "/openApi/swap/v2/user/positions", {"symbol": SYMBOL})]
    assert held == [
        BingxPosition(
            symbol=SYMBOL,
            side="SHORT",
            amount=Decimal("0.05"),
            isolated=True,
            leverage=Decimal(2),
        )
    ]


async def test_an_amount_sent_with_a_minus_sign_is_still_positive_and_the_side_is_unchanged() -> (
    None
):
    client, _ = _client([_position_row("-0.05", positionSide="LONG")])

    (held,) = await client.positions(SYMBOL)

    assert held.side == "LONG"
    assert held.amount == Decimal("0.05")


async def test_a_flat_row_is_dropped_and_no_position_is_an_empty_list() -> None:
    client, _ = _client([_position_row("0.0000")], [])

    assert await client.positions(SYMBOL) == []
    assert await client.positions(SYMBOL) == []


async def test_positions_of_the_whole_account_send_no_symbol() -> None:
    client, transport = _client([_position_row(), _position_row(symbol="BTC-USDT")])

    held = await client.positions()

    assert transport.calls == [("GET", "/openApi/swap/v2/user/positions", {})]
    assert [position.symbol for position in held] == [SYMBOL, "BTC-USDT"]


async def test_a_row_of_another_symbol_is_never_returned_for_this_one() -> None:
    client, _ = _client([_position_row(symbol="BTC-USDT")])

    assert await client.positions(SYMBOL) == []


@pytest.mark.parametrize(
    "row",
    [
        {"symbol": SYMBOL, "positionSide": "SHORT"},
        _position_row(None),
        _position_row(""),
        _position_row("abc"),
        _position_row("NaN"),
    ],
)
async def test_a_row_with_no_readable_amount_is_an_error_never_flat(row: dict[str, Any]) -> None:
    client, _ = _client([row])

    with pytest.raises(BingxApiError, match="positionAmt"):
        await client.positions(SYMBOL)


@pytest.mark.parametrize("side", ["BOTH", "", None, "long"])
async def test_an_open_row_with_no_long_or_short_side_is_an_error(side: Any) -> None:
    client, _ = _client([_position_row(positionSide=side)])

    with pytest.raises(BingxApiError, match="positionSide"):
        await client.positions(SYMBOL)


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("false", False), ("True", True)])
async def test_the_position_mode_arrives_as_text(raw: str, expected: bool) -> None:
    client, transport = _client({"dualSidePosition": raw})

    assert await client.dual_side_position() is expected
    assert transport.calls == [("GET", "/openApi/swap/v1/positionSide/dual", {})]


@pytest.mark.parametrize("value", [None, "", "maybe", 1])
async def test_an_unreadable_position_mode_is_an_error_never_one_way(value: Any) -> None:
    client, _ = _client({"dualSidePosition": value})

    with pytest.raises(BingxApiError, match="dualSidePosition"):
        await client.dual_side_position()


async def test_the_margin_type_is_read_per_symbol() -> None:
    client, transport = _client({"marginType": "CROSSED"})

    assert await client.margin_type(SYMBOL) == "CROSSED"
    assert transport.calls == [("GET", "/openApi/swap/v2/trade/marginType", {"symbol": SYMBOL})]


async def test_a_margin_type_answer_with_no_type_is_an_error() -> None:
    client, _ = _client({})

    with pytest.raises(BingxApiError, match="marginType"):
        await client.margin_type(SYMBOL)


async def test_the_leverage_is_read_per_side() -> None:
    client, transport = _client({"longLeverage": 5, "shortLeverage": "3"})

    assert await client.leverage(SYMBOL) == BingxLeverage(long=Decimal(5), short=Decimal(3))
    assert transport.calls == [("GET", "/openApi/swap/v2/trade/leverage", {"symbol": SYMBOL})]


async def test_an_unreadable_leverage_is_an_error() -> None:
    client, _ = _client({"longLeverage": 5})

    with pytest.raises(BingxApiError, match="shortLeverage"):
        await client.leverage(SYMBOL)


# --- setting writes ----------------------------------------------------------------------


async def test_the_margin_type_is_set_with_a_post() -> None:
    client, transport = _client({"msg": ""})

    await client.set_margin_type(SYMBOL, "ISOLATED")

    assert transport.calls == [
        ("POST", "/openApi/swap/v2/trade/marginType", {"symbol": SYMBOL, "marginType": "ISOLATED"})
    ]


async def test_a_margin_type_that_is_not_a_known_one_is_refused_before_sending() -> None:
    client, transport = _client()

    with pytest.raises(ValueError, match="marginType"):
        await client.set_margin_type(SYMBOL, "isolated")

    assert transport.calls == []


async def test_the_leverage_is_set_for_both_sides_in_one_way_mode() -> None:
    client, transport = _client({"leverage": 3, "symbol": SYMBOL})

    await client.set_leverage(SYMBOL, Decimal("3"))

    assert transport.calls == [
        (
            "POST",
            "/openApi/swap/v2/trade/leverage",
            {"symbol": SYMBOL, "side": "BOTH", "leverage": "3"},
        )
    ]


@pytest.mark.parametrize("leverage", [Decimal(0), Decimal(-2), Decimal("2.5")])
async def test_a_leverage_that_is_not_a_positive_whole_number_is_refused_before_sending(
    leverage: Decimal,
) -> None:
    client, transport = _client()

    with pytest.raises(ValueError, match="leverage"):
        await client.set_leverage(SYMBOL, leverage)

    assert transport.calls == []


# --- the opening and the close -----------------------------------------------------------


async def test_an_opening_is_a_market_order_with_its_stop_attached_as_json() -> None:
    client, transport = _client({"order": {"orderId": 1234567890123456789, "clientOrderId": OWN}})

    placed = await client.place_market(
        SYMBOL,
        side="SELL",
        quantity=Decimal("0.05"),
        client_order_id=OWN,
        reduce_only=False,
        stop_price="69.950",
    )

    assert placed == BingxPlacedOrder(order_id="1234567890123456789", client_order_id=OWN)
    (kind, path, params) = transport.calls[0]
    assert (kind, path) == ("POST", "/openApi/swap/v2/trade/order")
    stop_loss = params.pop("stopLoss")
    assert params == {
        "symbol": SYMBOL,
        "side": "SELL",
        "positionSide": "BOTH",
        "type": "MARKET",
        "quantity": "0.05",
        "clientOrderId": OWN,
    }
    # The price is written as the text it was given: a float would drop or add digits.
    assert stop_loss == '{"type":"STOP_MARKET","stopPrice":69.950,"workingType":"MARK_PRICE"}'
    assert json.loads(stop_loss)["workingType"] == "MARK_PRICE"


async def test_the_quantity_is_sent_as_plain_digits() -> None:
    client, transport = _client({"order": {"orderId": "1"}})

    await client.place_market(
        SYMBOL,
        side="BUY",
        quantity=Decimal("1E+2"),
        client_order_id=OWN,
        reduce_only=False,
    )

    assert transport.calls[0][2]["quantity"] == "100"


async def test_a_reduce_only_close_carries_the_flag_its_own_id_and_no_stop() -> None:
    client, transport = _client({"order": {"orderId": 99}})

    placed = await client.place_market(
        SYMBOL,
        side="BUY",
        quantity=Decimal("0.05"),
        client_order_id=CLOSE_ID,
        reduce_only=True,
    )

    assert placed == BingxPlacedOrder(order_id="99", client_order_id=CLOSE_ID)
    assert transport.calls[0][2] == {
        "symbol": SYMBOL,
        "side": "BUY",
        "positionSide": "BOTH",
        "type": "MARKET",
        "quantity": "0.05",
        "clientOrderId": CLOSE_ID,
        "reduceOnly": "true",
    }


async def test_an_opening_sends_no_reduce_only_parameter() -> None:
    client, transport = _client({"order": {"orderId": 1}})

    await client.place_market(
        SYMBOL, side="SELL", quantity=Decimal("0.05"), client_order_id=OWN, reduce_only=False
    )

    assert "reduceOnly" not in transport.calls[0][2]
    assert "stopLoss" not in transport.calls[0][2]


@pytest.mark.parametrize(
    "overrides",
    [
        {"side": "sell"},
        {"side": "LONG"},
        {"quantity": Decimal(0)},
        {"quantity": Decimal("-1")},
        {"client_order_id": OWN.replace("-", "")},
        {"client_order_id": OWN.upper()},
        {"client_order_id": "not-a-uuid"},
        {"reduce_only": True, "stop_price": "69.95"},
        {"stop_price": "6.9e1"},
        {"stop_price": "-69.95"},
        {"stop_price": "0"},
        {"stop_price": ""},
    ],
)
async def test_bad_input_is_refused_before_anything_is_sent(overrides: dict[str, Any]) -> None:
    client, transport = _client()
    args: dict[str, Any] = {
        "side": "SELL",
        "quantity": Decimal("0.05"),
        "client_order_id": OWN,
        "reduce_only": False,
    }
    args.update(overrides)

    with pytest.raises(ValueError):
        await client.place_market(SYMBOL, **args)

    assert transport.calls == []


async def test_an_acknowledgement_with_no_order_id_is_an_error_without_a_code() -> None:
    client, _ = _client({"order": {}})

    with pytest.raises(BingxApiError, match="orderId") as raised:
        await client.place_market(
            SYMBOL, side="SELL", quantity=Decimal("0.05"), client_order_id=OWN, reduce_only=False
        )

    # No code and no status: the adapter reads it as ambiguous, because the order may exist.
    assert raised.value.code is None
    assert raised.value.http_status is None


async def test_a_refusal_of_the_write_reaches_the_caller_with_its_code() -> None:
    refusal = BingxApiError("101400 mismatch", code="101400")
    client, _ = _client(refusal)

    with pytest.raises(BingxApiError) as raised:
        await client.place_market(
            SYMBOL, side="BUY", quantity=Decimal("0.05"), client_order_id=OWN, reduce_only=True
        )

    assert raised.value is refusal


# --- the order, open orders, fills -------------------------------------------------------


async def test_an_order_is_read_by_the_client_order_id() -> None:
    client, transport = _client({"order": _order_row()})

    order = await client.order(SYMBOL, client_order_id=OWN)

    assert transport.calls == [
        (
            "GET",
            "/openApi/swap/v2/trade/order",
            {"symbol": SYMBOL, "clientOrderId": OWN},
        )
    ]
    assert order == BingxOrder(
        order_id="1234567890123456789",
        client_order_id=OWN,
        status="FILLED",
        side="SELL",
        executed_quantity=Decimal("0.05"),
        average_price=Decimal("53.809"),
    )


async def test_an_order_is_read_by_its_order_id() -> None:
    client, transport = _client({"order": _order_row(executedQty="0", avgPrice="0.000")})

    order = await client.order(SYMBOL, order_id="1234567890123456789")

    assert transport.calls[0][2] == {"symbol": SYMBOL, "orderId": "1234567890123456789"}
    assert order is not None
    assert order.executed_quantity == Decimal(0)


@pytest.mark.parametrize("trigger", [1999000000000000002, "1999000000000000002"])
async def test_a_fired_stop_names_the_order_it_triggered(trigger: Any) -> None:
    """BX.7: a fired stop reads FILLED by its own id, but its fill is booked under the order
    it triggered, which ``triggerOrderId`` names."""
    client, _ = _client({"order": _order_row(type="STOP_MARKET", triggerOrderId=trigger)})

    order = await client.order(SYMBOL, order_id="1234567890123456789")

    assert order is not None
    assert order.trigger_order_id == "1999000000000000002"


@pytest.mark.parametrize("trigger", [None, "", 0, "0", False, 1.5])
async def test_an_order_that_triggered_nothing_names_no_order(trigger: Any) -> None:
    """An absent id may come as zero, as ``positionID`` does on a stop's row (BX.7)."""
    row = _order_row() if trigger is None else _order_row(triggerOrderId=trigger)
    client, _ = _client({"order": row})

    order = await client.order(SYMBOL, client_order_id=OWN)

    assert order is not None
    assert order.trigger_order_id == ""


async def test_an_order_that_never_filled_has_no_average_price_when_the_field_is_empty() -> None:
    client, _ = _client({"order": _order_row(status="NEW", executedQty="0", avgPrice="")})

    order = await client.order(SYMBOL, client_order_id=OWN)

    assert order is not None
    assert order.average_price is None


async def test_no_such_order_is_none_and_nothing_else_is() -> None:
    client, _ = _client(BingxApiError("109421 order not exist", code="109421"))

    assert await client.order(SYMBOL, client_order_id=OWN) is None


@pytest.mark.parametrize(
    "error",
    [
        BingxApiError("100500 busy", code="100500"),
        BingxApiError("109400 bad", code="109400"),
        BingxApiError("GET /x failed: ReadTimeout"),
        BingxApiError("HTTP 503", http_status=503),
        BingxApiError("109421 order not exist", code="109421", http_status=500),
    ],
)
async def test_every_other_failure_of_a_lookup_still_raises(error: BingxApiError) -> None:
    client, _ = _client(error)

    with pytest.raises(BingxApiError) as raised:
        await client.order(SYMBOL, client_order_id=OWN)

    assert raised.value is error


async def test_an_order_lookup_needs_exactly_one_handle() -> None:
    client, transport = _client()

    with pytest.raises(ValueError, match="exactly one"):
        await client.order(SYMBOL)
    with pytest.raises(ValueError, match="exactly one"):
        await client.order(SYMBOL, client_order_id=OWN, order_id="1")

    assert transport.calls == []


async def test_an_order_answer_with_no_order_is_an_error() -> None:
    client, _ = _client(None)

    with pytest.raises(BingxApiError, match="no order"):
        await client.order(SYMBOL, client_order_id=OWN)


@pytest.mark.parametrize("field", ["executedQty", "status"])
async def test_an_order_whose_figures_cannot_be_read_is_an_error(field: str) -> None:
    client, _ = _client({"order": _order_row(**{field: None})})

    with pytest.raises(BingxApiError, match=field):
        await client.order(SYMBOL, client_order_id=OWN)


async def test_open_orders_name_the_resting_stop_by_type_and_side_with_no_client_id() -> None:
    client, transport = _client({"orders": [_stop_row()]})

    resting = await client.open_orders(SYMBOL)

    assert transport.calls == [("GET", "/openApi/swap/v2/trade/openOrders", {"symbol": SYMBOL})]
    assert resting == [
        BingxOpenOrder(
            order_id="1234567890123456790",
            client_order_id="",
            type="STOP_MARKET",
            side="BUY",
            position_side="BOTH",
            stop_price=Decimal("69.950"),
            working_type="MARK_PRICE",
        )
    ]


async def test_no_resting_order_is_an_empty_list_whatever_shape_says_so() -> None:
    client, _ = _client({"orders": []}, {"orders": None}, [])

    assert await client.open_orders(SYMBOL) == []
    assert await client.open_orders(SYMBOL) == []
    assert await client.open_orders(SYMBOL) == []


async def test_rows_under_a_name_the_client_does_not_know_are_an_error_never_no_rows() -> None:
    # Read as "nothing rests", a renamed wrapper would make every stop look missing and every
    # fill look absent, without a single log line.
    client, _ = _client({"openOrders": [_stop_row()]}, {"fillOrders": [_fill_row()]})

    with pytest.raises(BingxApiError):
        await client.open_orders(SYMBOL)
    with pytest.raises(BingxApiError):
        await client.fills(SYMBOL, "1234567890123456789", start_ms=1_000, end_ms=2_000)


async def test_an_open_order_with_no_trigger_price_has_none() -> None:
    row = _stop_row(type="LIMIT")
    del row["stopPrice"]
    client, _ = _client({"orders": [row]})

    (resting,) = await client.open_orders(SYMBOL)

    assert resting.stop_price is None


async def test_the_fills_of_an_order_are_read_in_coin_over_a_window() -> None:
    client, transport = _client({"fill_orders": [_fill_row()]})

    fills = await client.fills(SYMBOL, "1234567890123456789", start_ms=1_000, end_ms=2_000)

    assert transport.calls == [
        (
            "GET",
            "/openApi/swap/v2/trade/allFillOrders",
            {
                "symbol": SYMBOL,
                "tradingUnit": "COIN",
                "startTs": "1000",
                "endTs": "2000",
                "orderId": "1234567890123456789",
            },
        )
    ]
    assert fills == [
        BingxFill(
            order_id="1234567890123456789",
            symbol=SYMBOL,
            side="SELL",
            price=Decimal("53.809"),
            quantity=Decimal("0.05"),
            fee=Decimal("0.001345"),
            fee_currency="USDT",
            filled_ms=1_797_413_415_123,
        )
    ]


async def test_a_charge_arrives_negative_and_a_rebate_positive_as_bingx_signs_them() -> None:
    """D5: the fee is ``-commission``. BingX sends a charge as a NEGATIVE commission; the
    ledger's convention is a charge as a positive fee, so the sign flips once, here."""
    client, _ = _client(
        {"fill_orders": [_fill_row(commission="-0.002"), _fill_row(commission="0.001")]}
    )

    charged, rebated = await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)

    assert charged.fee == Decimal("0.002")
    assert rebated.fee == Decimal("-0.001")


async def test_a_zero_commission_is_a_zero_fee() -> None:
    client, _ = _client({"fill_orders": [_fill_row(commission="0")]})

    (fill,) = await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)

    assert fill.fee == 0
    assert str(fill.fee) == "0"


async def test_a_fill_of_another_order_is_never_returned() -> None:
    client, _ = _client({"fill_orders": [_fill_row(orderId="42")]})

    assert await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2) == []


async def test_a_fill_is_never_read_through_a_float() -> None:
    client, _ = _client(
        {"fill_orders": [_fill_row(price="12345678901234567.89", volume="0.123456789012345678")]}
    )

    (fill,) = await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)

    assert fill.price == Decimal("12345678901234567.89")
    assert fill.quantity == Decimal("0.123456789012345678")


@pytest.mark.parametrize(
    "field", ["price", "volume", "commission", "currency", "filledTm", "orderId", "side"]
)
async def test_a_fill_with_a_missing_field_is_an_error_never_booked(field: str) -> None:
    row = _fill_row()
    del row[field]
    client, _ = _client({"fill_orders": [row]})

    with pytest.raises(BingxApiError, match=field):
        await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)


async def test_a_fill_time_that_is_not_a_time_is_an_error() -> None:
    client, _ = _client({"fill_orders": [_fill_row(filledTm="yesterday")]})

    with pytest.raises(BingxApiError, match="filledTm"):
        await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)


@pytest.mark.parametrize(
    ("raw", "ms"),
    [
        ("2026-12-16T09:30:15.123+0000", 1_797_413_415_123),
        ("2026-12-16T09:30:15.123Z", 1_797_413_415_123),
        ("2026-12-16T09:30:15+00:00", 1_797_413_415_000),
        ("2026-12-16T17:30:15.123+08:00", 1_797_413_415_123),
        ("1797413415123", 1_797_413_415_123),
    ],
)
async def test_the_fill_time_is_whole_milliseconds_of_the_same_instant(raw: str, ms: int) -> None:
    client, _ = _client({"fill_orders": [_fill_row(filledTm=raw)]})

    (fill,) = await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)

    assert fill.filled_ms == ms


async def test_the_fill_id_is_order_time_volume_and_price_and_ignores_trailing_zeros() -> None:
    client, _ = _client({"fill_orders": [_fill_row(), _fill_row(volume="0.0500", price="53.8090")]})

    first, second = await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)

    assert first.fill_id == "1234567890123456789:1797413415123:0.05:53.809"
    assert second.fill_id == first.fill_id


async def test_the_fill_id_never_uses_an_exponent() -> None:
    client, _ = _client({"fill_orders": [_fill_row(volume="100", price="2E+2")]})

    (fill,) = await client.fills(SYMBOL, "1234567890123456789", start_ms=1, end_ms=2)

    assert fill.fill_id == "1234567890123456789:1797413415123:100:200"


@pytest.mark.parametrize(("start", "end"), [(5, 4), (0, MAX_FILL_WINDOW_MS + 1), (-1, 10)])
async def test_a_window_longer_than_seven_days_or_backwards_is_refused_before_sending(
    start: int, end: int
) -> None:
    client, transport = _client()

    with pytest.raises(ValueError, match="window"):
        await client.fills(SYMBOL, "1", start_ms=start, end_ms=end)

    assert transport.calls == []


async def test_a_window_of_exactly_seven_days_is_sent() -> None:
    client, transport = _client({"fill_orders": []})

    await client.fills(SYMBOL, "1", start_ms=0, end_ms=MAX_FILL_WINDOW_MS)

    assert transport.calls[0][2]["endTs"] == str(MAX_FILL_WINDOW_MS)


async def test_a_symbols_fills_are_read_in_coin_over_a_window_whatever_the_order() -> None:
    """Reconciliation asks for every fill of a market, the ones of an order this system never
    placed included, so the window read names no order."""
    client, transport = _client(
        {"fill_orders": [_fill_row(), _fill_row(orderId="42", side="BUY", volume="0.02")]}
    )

    fills = await client.fills_in_window(SYMBOL, start_ms=1_000, end_ms=2_000)

    assert transport.calls == [
        (
            "GET",
            "/openApi/swap/v2/trade/allFillOrders",
            {"symbol": SYMBOL, "tradingUnit": "COIN", "startTs": "1000", "endTs": "2000"},
        )
    ]
    assert [(fill.order_id, fill.side, fill.quantity) for fill in fills] == [
        ("1234567890123456789", "SELL", Decimal("0.05")),
        ("42", "BUY", Decimal("0.02")),
    ]
    assert fills[0].fee == Decimal("0.001345")


async def test_a_window_fill_of_another_symbol_is_never_returned() -> None:
    client, _ = _client({"fill_orders": [_fill_row(symbol="BTC-USDT")]})

    assert await client.fills_in_window(SYMBOL, start_ms=1, end_ms=2) == []


async def test_a_window_fill_that_names_no_symbol_is_an_error_never_booked() -> None:
    # Without its symbol a fill cannot be put under a market, and dropping it would hide a
    # fill of this one.
    row = _fill_row()
    del row["symbol"]
    client, _ = _client({"fill_orders": [row]})

    with pytest.raises(BingxApiError, match="symbol"):
        await client.fills_in_window(SYMBOL, start_ms=1, end_ms=2)


async def test_a_window_answer_as_long_as_the_row_cap_is_refused_as_possibly_cut_short() -> None:
    """``allFillOrders`` takes no page and its row cap is not verified (BX.7): an answer that
    reaches the cap may have dropped fills, so it is refused rather than read as complete."""
    rows = [_fill_row(price=str(50 + index)) for index in range(FILL_WINDOW_ROW_CAP)]
    client, _ = _client({"fill_orders": rows})

    with pytest.raises(BingxApiError, match="cut short"):
        await client.fills_in_window(SYMBOL, start_ms=1, end_ms=2)


async def test_a_window_answer_one_row_under_the_cap_is_read() -> None:
    rows = [_fill_row(price=str(50 + index)) for index in range(FILL_WINDOW_ROW_CAP - 1)]
    client, _ = _client({"fill_orders": rows})

    fills = await client.fills_in_window(SYMBOL, start_ms=1, end_ms=2)

    assert len(fills) == FILL_WINDOW_ROW_CAP - 1


@pytest.mark.parametrize(("start", "end"), [(5, 4), (0, MAX_FILL_WINDOW_MS + 1), (-1, 10)])
async def test_a_symbol_window_longer_than_seven_days_or_backwards_is_refused_before_sending(
    start: int, end: int
) -> None:
    client, transport = _client()

    with pytest.raises(ValueError, match="window"):
        await client.fills_in_window(SYMBOL, start_ms=start, end_ms=end)

    assert transport.calls == []


# --- factory -------------------------------------------------------------------------------


class FrozenClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)


async def test_a_symbols_orders_are_read_over_a_window_with_the_order_each_was_triggered_by() -> (
    None
):
    """BX.7: a fired stop's fills sit under the order it created, and only that order names
    the stop, in its ``triggerOrderId``. ``allOrders`` is where it is found."""
    client, transport = _client(
        {
            "orders": [
                _order_row(orderId=1999000000000000002, triggerOrderId=1999000000000000001),
                _order_row(orderId="42", side="BUY", triggerOrderId=0),
                _order_row(orderId="43", symbol="BTC-USDT"),
            ]
        }
    )

    orders = await client.orders_in_window(SYMBOL, start_ms=1_000, end_ms=2_000)

    assert transport.calls == [
        (
            "GET",
            "/openApi/swap/v2/trade/allOrders",
            {"symbol": SYMBOL, "startTime": "1000", "endTime": "2000", "limit": "1000"},
        )
    ]
    assert [(order.order_id, order.side, order.trigger_order_id) for order in orders] == [
        ("1999000000000000002", "SELL", "1999000000000000001"),
        ("42", "BUY", ""),
    ]


async def test_a_bare_list_of_orders_is_read_as_well() -> None:
    client, _ = _client([_order_row(orderId="42")])

    orders = await client.orders_in_window(SYMBOL, start_ms=1, end_ms=2)

    assert [order.order_id for order in orders] == ["42"]


async def test_an_orders_window_as_long_as_its_limit_is_refused_as_possibly_cut_short() -> None:
    client, _ = _client({"orders": [_order_row(orderId=str(n)) for n in range(1000)]})

    with pytest.raises(BingxApiError, match="cut short"):
        await client.orders_in_window(SYMBOL, start_ms=1, end_ms=2)


async def test_an_order_in_the_window_that_names_no_symbol_is_an_error() -> None:
    row = _order_row()
    del row["symbol"]
    client, _ = _client({"orders": [row]})

    with pytest.raises(BingxApiError, match="symbol"):
        await client.orders_in_window(SYMBOL, start_ms=1, end_ms=2)


async def test_an_orders_window_longer_than_seven_days_is_refused_before_sending() -> None:
    client, transport = _client()

    with pytest.raises(ValueError, match="7 days"):
        await client.orders_in_window(SYMBOL, start_ms=0, end_ms=7 * 24 * 3_600_000 + 1)

    assert transport.calls == []


async def test_the_factory_yields_a_trade_client_for_the_credentials() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    async with trade_client(settings, CREDENTIALS, FrozenClock()) as client:
        assert isinstance(client, BingxTradeClient)


async def test_the_client_goes_through_the_real_transport_end_to_end() -> None:
    """One round through ``BingxTransport`` and the signer: the JSON stop is URL-encoded
    on the wire and the answer's ``data`` reaches the parser."""
    from strategy_manager.shared.infrastructure.bingx.http import bingx_http_client
    from strategy_manager.shared.infrastructure.bingx.signer import BingxSigner
    from strategy_manager.shared.infrastructure.bingx.transport import BingxTransport

    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": {"order": {"orderId": 7}}})

    http = bingx_http_client(
        base_url="https://bingx.test", timeout_seconds=5, transport=httpx.MockTransport(answer)
    )
    client = BingxTradeClient(BingxTransport(http, BingxSigner(CREDENTIALS, FrozenClock())))

    placed = await client.place_market(
        SYMBOL,
        side="SELL",
        quantity=Decimal("0.05"),
        client_order_id=OWN,
        reduce_only=False,
        stop_price="69.950",
    )

    assert placed.order_id == "7"
    assert seen[0].method == "POST"
    assert "%22stopPrice%22%3A69.950" in seen[0].url.query.decode()
    assert seen[0].content == b""
