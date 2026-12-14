"""The OKX trade client: instrument, position, leverage, orders, fills, algo orders.

Payload shapes follow what the live probes recorded (OKX.4, OKX.6, OKX.6b in
``openspec/changes/okx/tasks.md``), reduced to the fields read; values are made up.
Requests go through ``httpx.MockTransport`` and each test asserts the exact request.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.factory import trade_client
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.signer import OkxCredentials, OkxSigner
from strategy_manager.shared.infrastructure.okx.trade_client import (
    OkxAccountModes,
    OkxAlgoOrder,
    OkxFill,
    OkxHeldPosition,
    OkxOrder,
    OkxPlacedOrder,
    OkxPosition,
    OkxTradeClient,
)
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport

INST = "SOL-USDT-SWAP"
OWN = "0123456789abcdef0123456789abcdef"
STOP_ID = "fedcba9876543210fedcba9876543210"
CREDENTIALS = OkxCredentials("FAKE-KEY", "FAKE-SECRET", "FAKE-PASS")


class FrozenClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)


def _ok(*rows: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"code": "0", "msg": "", "data": list(rows)})


def _client(*answers: httpx.Response) -> tuple[OkxTradeClient, list[httpx.Request]]:
    """A client that answers each request with the next of ``answers``."""
    seen: list[httpx.Request] = []
    queue = list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return queue.pop(0)

    http = okx_http_client(
        base_url="https://okx.test", timeout_seconds=5, transport=httpx.MockTransport(handler)
    )
    signer = OkxSigner(CREDENTIALS, FrozenClock())
    return OkxTradeClient(OkxTransport(http, signer)), seen


def _body(request: httpx.Request) -> Any:
    return json.loads(request.content)


def _instrument_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "instId": INST,
        "ctType": "linear",
        "settleCcy": "USDT",
        "ctValCcy": "SOL",
        "ctVal": "1",
        "lotSz": "0.01",
        "minSz": "0.01",
        "tickSz": "0.01",
        "maxMktSz": "1000",
        "state": "live",
    }
    row.update(overrides)
    return row


def _position_row(pos: str = "0.01", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "instId": INST,
        "pos": pos,
        "posSide": "net",
        "mgnMode": "isolated",
        "avgPx": "56.21",
    }
    row.update(overrides)
    return row


def _algo_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "instId": INST,
        "algoId": "1700000000000000001",
        "algoClOrdId": STOP_ID,
        "state": "live",
        "side": "sell",
        "sz": "0.01",
        "actualSz": "",
        "slTriggerPx": "50.57",
        "ordIdList": [],
    }
    row.update(overrides)
    return row


# --- reads ---------------------------------------------------------------------


async def test_instrument_reads_the_swap_row_and_builds_the_rules() -> None:
    client, seen = _client(_ok(_instrument_row()))

    instrument = await client.instrument(INST)

    assert seen[0].method == "GET"
    assert seen[0].url.path == "/api/v5/public/instruments"
    assert dict(seen[0].url.params) == {"instType": "SWAP", "instId": INST}
    assert instrument.inst_id == INST
    assert instrument.ct_val == Decimal("1")
    assert instrument.lot_size == Decimal("0.01")
    assert instrument.tick_size == Decimal("0.01")


async def test_instrument_refuses_one_that_is_not_served() -> None:
    client, _ = _client(_ok(_instrument_row(ctType="inverse")))

    with pytest.raises(OkxRuleRefusal, match="linear"):
        await client.instrument(INST)


async def test_an_instrument_okx_does_not_list_is_an_error() -> None:
    client, _ = _client(_ok())

    with pytest.raises(OkxApiError, match="does not list"):
        await client.instrument(INST)


async def test_mark_price_reads_mark_px() -> None:
    client, seen = _client(_ok({"instId": INST, "markPx": "56.23", "ts": "1"}))

    assert await client.mark_price(INST) == Decimal("56.23")
    assert seen[0].url.path == "/api/v5/public/mark-price"
    assert dict(seen[0].url.params) == {"instType": "SWAP", "instId": INST}


async def test_a_mark_price_that_cannot_be_read_is_an_error() -> None:
    client, _ = _client(_ok({"instId": INST, "markPx": ""}))

    with pytest.raises(OkxApiError, match="markPx"):
        await client.mark_price(INST)


async def test_account_modes_read_the_level_and_the_position_mode() -> None:
    client, seen = _client(_ok({"uid": "1", "acctLv": "2", "posMode": "net_mode", "perm": "x"}))

    assert await client.account_modes() == OkxAccountModes(
        account_level="2", position_mode="net_mode"
    )
    assert seen[0].url.path == "/api/v5/account/config"


async def test_a_long_position_is_its_signed_contracts() -> None:
    client, seen = _client(_ok(_position_row("0.01")))

    assert await client.position(INST) == OkxPosition(
        contracts=Decimal("0.01"), margin_mode="isolated", position_side="net"
    )
    assert seen[0].url.path == "/api/v5/account/positions"
    assert dict(seen[0].url.params) == {"instType": "SWAP", "instId": INST}


async def test_a_short_position_is_negative() -> None:
    client, _ = _client(_ok(_position_row("-0.5")))

    assert (await client.position(INST)).contracts == Decimal("-0.5")


async def test_a_listed_row_with_zero_contracts_is_flat() -> None:
    """D5: OKX keeps listing a closed position, with ``pos: "0"`` and empty fields."""
    client, _ = _client(_ok(_position_row("0", mgnMode="", avgPx="")))

    position = await client.position(INST)

    assert position.contracts == Decimal("0")
    assert position.is_flat


async def test_no_rows_is_flat() -> None:
    client, _ = _client(_ok())

    assert (await client.position(INST)).is_flat


async def test_a_position_in_another_margin_mode_is_visible_to_the_caller() -> None:
    client, _ = _client(_ok(_position_row("0.01", mgnMode="cross")))

    position = await client.position(INST)

    assert position.contracts == Decimal("0.01")
    assert position.margin_mode == "cross"
    assert not position.is_isolated_net


async def test_a_hedged_position_is_visible_as_its_side() -> None:
    client, _ = _client(_ok(_position_row("0.01", posSide="long")))

    assert not (await client.position(INST)).is_isolated_net


async def test_an_isolated_net_position_is_recognised() -> None:
    client, _ = _client(_ok(_position_row()))

    assert (await client.position(INST)).is_isolated_net


async def test_two_open_rows_are_refused_rather_than_summed() -> None:
    client, _ = _client(_ok(_position_row("0.01", posSide="long"), _position_row("-0.01")))

    with pytest.raises(OkxApiError, match="more than one"):
        await client.position(INST)


async def test_a_position_that_cannot_be_read_is_never_flat() -> None:
    client, _ = _client(httpx.Response(200, json={"code": "50013", "msg": "busy", "data": []}))

    with pytest.raises(OkxApiError) as caught:
        await client.position(INST)

    assert caught.value.code == "50013"


async def test_isolated_leverage_matches_the_entry_by_instrument() -> None:
    other = {"instId": "BTC-USDT-SWAP", "lever": "20", "mgnMode": "isolated", "posSide": "net"}
    mine = {"instId": INST, "lever": "3", "mgnMode": "isolated", "posSide": "net"}
    client, seen = _client(_ok(other, mine))

    assert await client.isolated_leverage(INST) == Decimal("3")
    assert seen[0].url.path == "/api/v5/account/leverage-info"
    assert dict(seen[0].url.params) == {"instId": INST, "mgnMode": "isolated"}


async def test_a_leverage_list_without_the_instrument_is_an_error() -> None:
    other = {"instId": "BTC-USDT-SWAP", "lever": "20", "mgnMode": "isolated", "posSide": "net"}
    client, _ = _client(_ok(other))

    with pytest.raises(OkxApiError, match="leverage"):
        await client.isolated_leverage(INST)


# --- leverage write ----------------------------------------------------------------


async def test_set_isolated_leverage_posts_the_isolated_mode() -> None:
    client, seen = _client(
        _ok({"lever": "2", "mgnMode": "isolated", "instId": INST, "posSide": ""})
    )

    await client.set_isolated_leverage(INST, Decimal("2"))

    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/v5/account/set-leverage"
    assert _body(seen[0]) == {"instId": INST, "lever": "2", "mgnMode": "isolated"}


async def test_set_isolated_leverage_refused_keeps_the_code() -> None:
    client, _ = _client(
        httpx.Response(200, json={"code": "59000", "msg": "Settings failed", "data": []})
    )

    with pytest.raises(OkxApiError) as caught:
        await client.set_isolated_leverage(INST, Decimal("2"))

    assert caught.value.code == "59000"


# --- placing -------------------------------------------------------------------------


async def test_an_opening_carries_the_stop_attached_on_the_mark_price() -> None:
    client, seen = _client(
        _ok({"ordId": "9001", "clOrdId": OWN, "sCode": "0", "sMsg": "Order placed"})
    )

    placed = await client.place_market(
        INST,
        side="buy",
        contracts=Decimal("0.01"),
        client_order_id=OWN,
        reduce_only=False,
        stop_trigger=Decimal("50.57"),
        stop_client_order_id=STOP_ID,
    )

    assert placed == OkxPlacedOrder(order_id="9001", client_order_id=OWN)
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/v5/trade/order"
    assert _body(seen[0]) == {
        "instId": INST,
        "tdMode": "isolated",
        "side": "buy",
        "ordType": "market",
        "sz": "0.01",
        "clOrdId": OWN,
        "attachAlgoOrds": [
            {
                "attachAlgoClOrdId": STOP_ID,
                "slTriggerPx": "50.57",
                "slOrdPx": "-1",
                "slTriggerPxType": "mark",
            }
        ],
    }


async def test_a_reduce_only_close_is_flagged_and_has_no_stop() -> None:
    client, seen = _client(_ok({"ordId": "9002", "clOrdId": OWN, "sCode": "0"}))

    await client.place_market(
        INST, side="sell", contracts=Decimal("0.01"), client_order_id=OWN, reduce_only=True
    )

    assert _body(seen[0]) == {
        "instId": INST,
        "tdMode": "isolated",
        "side": "sell",
        "ordType": "market",
        "sz": "0.01",
        "clOrdId": OWN,
        "reduceOnly": True,
    }


async def test_a_trigger_is_sent_as_plain_decimal_text() -> None:
    client, seen = _client(_ok({"ordId": "1", "clOrdId": OWN, "sCode": "0"}))

    await client.place_market(
        "STX-USDT-SWAP",
        side="buy",
        contracts=Decimal("2"),
        client_order_id=OWN,
        reduce_only=False,
        stop_trigger=Decimal("5E-1"),
        stop_client_order_id=STOP_ID,
    )

    assert _body(seen[0])["attachAlgoOrds"][0]["slTriggerPx"] == "0.5"


async def test_a_reduce_only_order_with_a_stop_is_refused_before_it_is_sent() -> None:
    client, seen = _client()

    with pytest.raises(ValueError, match="reduce-only"):
        await client.place_market(
            INST,
            side="sell",
            contracts=Decimal("0.01"),
            client_order_id=OWN,
            reduce_only=True,
            stop_trigger=Decimal("50"),
            stop_client_order_id=STOP_ID,
        )

    assert seen == []


async def test_a_stop_needs_its_own_client_id() -> None:
    client, seen = _client()

    with pytest.raises(ValueError, match="stop_client_order_id"):
        await client.place_market(
            INST,
            side="buy",
            contracts=Decimal("0.01"),
            client_order_id=OWN,
            reduce_only=False,
            stop_trigger=Decimal("50"),
        )

    assert seen == []


@pytest.mark.parametrize(
    "bad",
    ["01234567-89ab-cdef-0123-456789abcdef", OWN[:-1], OWN + "0", "G" * 32, ""],
)
async def test_a_client_order_id_that_is_not_32_hex_digits_is_refused_before_it_is_sent(
    bad: str,
) -> None:
    client, seen = _client()

    with pytest.raises(ValueError, match="32 hex"):
        await client.place_market(
            INST, side="buy", contracts=Decimal("1"), client_order_id=bad, reduce_only=False
        )

    assert seen == []


async def test_a_stop_client_id_is_checked_too() -> None:
    client, seen = _client()

    with pytest.raises(ValueError, match="32 hex"):
        await client.place_market(
            INST,
            side="buy",
            contracts=Decimal("1"),
            client_order_id=OWN,
            reduce_only=False,
            stop_trigger=Decimal("50"),
            stop_client_order_id="not-hex",
        )

    assert seen == []


async def test_a_side_that_is_not_buy_or_sell_is_refused() -> None:
    client, seen = _client()

    with pytest.raises(ValueError, match="side"):
        await client.place_market(
            INST, side="long", contracts=Decimal("1"), client_order_id=OWN, reduce_only=False
        )

    assert seen == []


async def test_a_refused_order_surfaces_the_per_item_code() -> None:
    client, _ = _client(
        httpx.Response(
            200,
            json={
                "code": "1",
                "msg": "",
                "data": [{"ordId": "", "clOrdId": OWN, "sCode": "51008", "sMsg": "Insufficient"}],
            },
        )
    )

    with pytest.raises(OkxApiError) as caught:
        await client.place_market(
            INST, side="buy", contracts=Decimal("1"), client_order_id=OWN, reduce_only=False
        )

    assert caught.value.code == "1"
    assert caught.value.item_code == "51008"


async def test_a_key_that_does_not_trade_the_coin_surfaces_50123() -> None:
    client, _ = _client(
        httpx.Response(
            401,
            json={
                "code": "1",
                "msg": "",
                "data": [{"sCode": "50123", "sMsg": "No trading permission for the Crypto"}],
            },
        )
    )

    with pytest.raises(OkxApiError) as caught:
        await client.place_market(
            INST, side="buy", contracts=Decimal("1"), client_order_id=OWN, reduce_only=False
        )

    assert caught.value.item_code == "50123"
    assert caught.value.http_status == 401


async def test_a_zero_code_with_a_refused_row_is_still_a_refusal() -> None:
    client, _ = _client(_ok({"ordId": "", "clOrdId": OWN, "sCode": "51000", "sMsg": "bad clOrdId"}))

    with pytest.raises(OkxApiError) as caught:
        await client.place_market(
            INST, side="buy", contracts=Decimal("1"), client_order_id=OWN, reduce_only=False
        )

    assert caught.value.item_code == "51000"


async def test_an_answer_with_no_row_is_not_an_acknowledgement() -> None:
    client, _ = _client(_ok())

    with pytest.raises(OkxApiError, match="no row"):
        await client.place_market(
            INST, side="buy", contracts=Decimal("1"), client_order_id=OWN, reduce_only=False
        )


# --- order and fills ---------------------------------------------------------------


def _order_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "instId": INST,
        "ordId": "9001",
        "clOrdId": OWN,
        "state": "filled",
        "side": "buy",
        "avgPx": "56.21",
        "accFillSz": "0.01",
        "fee": "-0.00028105",
        "feeCcy": "USDT",
    }
    row.update(overrides)
    return row


async def test_order_by_client_id() -> None:
    client, seen = _client(_ok(_order_row()))

    order = await client.order(INST, client_order_id=OWN)

    assert order == OkxOrder(
        order_id="9001",
        client_order_id=OWN,
        state="filled",
        side="buy",
        average_price=Decimal("56.21"),
        filled_contracts=Decimal("0.01"),
        fee=Decimal("-0.00028105"),
        fee_currency="USDT",
    )
    assert seen[0].url.path == "/api/v5/trade/order"
    assert dict(seen[0].url.params) == {"instId": INST, "clOrdId": OWN}


async def test_order_by_exchange_id() -> None:
    client, seen = _client(_ok(_order_row()))

    await client.order(INST, order_id="9001")

    assert dict(seen[0].url.params) == {"instId": INST, "ordId": "9001"}


async def test_an_unfilled_order_has_no_price_and_zero_filled() -> None:
    client, _ = _client(_ok(_order_row(state="live", avgPx="", accFillSz="0", fee="", feeCcy="")))

    order = await client.order(INST, client_order_id=OWN)

    assert order is not None
    assert order.average_price is None
    assert order.filled_contracts == Decimal("0")
    assert order.fee == Decimal("0")


async def test_order_that_does_not_exist_is_none_only_on_51603() -> None:
    client, _ = _client(
        httpx.Response(200, json={"code": "51603", "msg": "Order does not exist", "data": []})
    )

    assert await client.order(INST, client_order_id=OWN) is None


async def test_any_other_failure_of_the_order_lookup_is_an_error() -> None:
    client, _ = _client(httpx.Response(200, json={"code": "50013", "msg": "busy", "data": []}))

    with pytest.raises(OkxApiError) as caught:
        await client.order(INST, client_order_id=OWN)

    assert caught.value.code == "50013"


async def test_an_empty_order_answer_is_an_error_not_a_missing_order() -> None:
    client, _ = _client(_ok())

    with pytest.raises(OkxApiError, match="no row"):
        await client.order(INST, client_order_id=OWN)


async def test_order_needs_exactly_one_id() -> None:
    client, seen = _client()

    with pytest.raises(ValueError, match="exactly one"):
        await client.order(INST)
    with pytest.raises(ValueError, match="exactly one"):
        await client.order(INST, client_order_id=OWN, order_id="9001")

    assert seen == []


async def test_fills_read_the_contracts_price_fee_and_whether_it_opened_or_closed() -> None:
    client, seen = _client(
        _ok(
            {
                "tradeId": "55",
                "ordId": "9001",
                "side": "buy",
                "fillPx": "56.21",
                "fillSz": "0.01",
                "fee": "-0.00028105",
                "feeCcy": "USDT",
                "subType": "1",
                "ts": "1765454400000",
            }
        )
    )

    fills = await client.fills(INST, "9001")

    assert fills == [
        OkxFill(
            trade_id="55",
            order_id="9001",
            side="buy",
            price=Decimal("56.21"),
            contracts=Decimal("0.01"),
            fee=Decimal("-0.00028105"),
            fee_currency="USDT",
            sub_type="1",
            timestamp_ms=1765454400000,
        )
    ]
    assert seen[0].url.path == "/api/v5/trade/fills"
    assert dict(seen[0].url.params) == {"instType": "SWAP", "instId": INST, "ordId": "9001"}


async def test_no_fills_yet_is_an_empty_list() -> None:
    client, _ = _client(_ok())

    assert await client.fills(INST, "9001") == []


async def test_a_fill_with_an_unreadable_price_is_an_error() -> None:
    client, _ = _client(_ok({"tradeId": "55", "side": "buy", "fillPx": "", "fillSz": "1"}))

    with pytest.raises(OkxApiError, match="fillPx"):
        await client.fills(INST, "9001")


# --- the account's whole position list ----------------------------------------------------


async def test_positions_lists_every_open_swap_row_with_its_instrument() -> None:
    other = _position_row("-2", instId="BTC-USDT-SWAP", mgnMode="cross")
    client, seen = _client(_ok(_position_row("0.01"), other))

    held = await client.positions()

    assert held == [
        OkxHeldPosition(
            INST,
            OkxPosition(contracts=Decimal("0.01"), margin_mode="isolated", position_side="net"),
        ),
        OkxHeldPosition(
            "BTC-USDT-SWAP",
            OkxPosition(contracts=Decimal("-2"), margin_mode="cross", position_side="net"),
        ),
    ]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/api/v5/account/positions"
    assert dict(seen[0].url.params) == {"instType": "SWAP"}


async def test_positions_drops_a_listed_row_with_zero_contracts() -> None:
    """D5: OKX keeps listing a closed position as a row with ``pos: "0"``."""
    closed = _position_row("0", mgnMode="")
    client, _ = _client(_ok(closed, _position_row("1", instId="X-USDT-SWAP")))

    held = await client.positions()

    assert [h.inst_id for h in held] == ["X-USDT-SWAP"]


async def test_positions_with_an_unreadable_pos_is_an_error_never_flat() -> None:
    client, _ = _client(_ok(_position_row("")))

    with pytest.raises(OkxApiError, match="pos"):
        await client.positions()


async def test_positions_with_no_rows_is_empty() -> None:
    client, _ = _client(_ok())

    assert await client.positions() == []


# --- fills history ------------------------------------------------------------------------


def _hist_row(bill_id: str, trade_id: str = "t", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "billId": bill_id,
        "tradeId": trade_id,
        "ordId": "9001",
        "side": "sell",
        "fillPx": "56.21",
        "fillSz": "0.01",
        "fee": "-0.0002",
        "feeCcy": "USDT",
        "subType": "2",
        "ts": "1765454400000",
    }
    row.update(overrides)
    return row


async def test_fills_history_asks_for_the_window_and_reads_each_fill() -> None:
    client, seen = _client(_ok(_hist_row("700", "55")))

    fills = await client.fills_history(INST, 1765000000000, 1765500000000, max_pages=5)

    assert fills == [
        OkxFill(
            trade_id="55",
            order_id="9001",
            side="sell",
            price=Decimal("56.21"),
            contracts=Decimal("0.01"),
            fee=Decimal("-0.0002"),
            fee_currency="USDT",
            sub_type="2",
            timestamp_ms=1765454400000,
            bill_id="700",
        )
    ]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/api/v5/trade/fills-history"
    assert dict(seen[0].url.params) == {
        "instType": "SWAP",
        "instId": INST,
        "begin": "1765000000000",
        "end": "1765500000000",
        "limit": "100",
    }


async def test_fills_history_pages_with_the_last_bill_id_until_a_short_page() -> None:
    first = [_hist_row(str(1000 - i), f"a{i}") for i in range(100)]
    second = [_hist_row("500", "b0"), _hist_row("499", "b1")]
    client, seen = _client(_ok(*first), _ok(*second))

    fills = await client.fills_history(INST, 1, 2, max_pages=5)

    assert len(fills) == 102
    assert fills[-1].trade_id == "b1"
    assert len(seen) == 2
    assert "after" not in dict(seen[0].url.params)
    assert dict(seen[1].url.params)["after"] == "901"


async def test_fills_history_that_outruns_max_pages_raises_rather_than_truncating() -> None:
    page = [_hist_row(str(1000 - i), f"a{i}") for i in range(100)]
    client, seen = _client(_ok(*page), _ok(*page))

    with pytest.raises(OkxApiError, match="2 pages"):
        await client.fills_history(INST, 1, 2, max_pages=2)

    assert len(seen) == 2


async def test_a_full_page_without_a_bill_id_cannot_be_paged() -> None:
    page = [_hist_row("", f"a{i}") for i in range(100)]
    client, _ = _client(_ok(*page))

    with pytest.raises(OkxApiError, match="billId"):
        await client.fills_history(INST, 1, 2, max_pages=5)


async def test_a_history_fill_with_an_unreadable_size_is_an_error() -> None:
    client, _ = _client(_ok(_hist_row("1", fillSz="")))

    with pytest.raises(OkxApiError, match="fillSz"):
        await client.fills_history(INST, 1, 2, max_pages=5)


# --- algo orders -----------------------------------------------------------------------


async def test_a_resting_stop_is_read_by_its_client_id() -> None:
    client, seen = _client(_ok(_algo_row()))

    stop = await client.algo_order(STOP_ID)

    assert stop == OkxAlgoOrder(
        inst_id=INST,
        algo_id="1700000000000000001",
        algo_client_order_id=STOP_ID,
        state="live",
        order_ids=(),
        actual_size=None,
        trigger_price=Decimal("50.57"),
    )
    assert seen[0].url.path == "/api/v5/trade/order-algo"
    assert dict(seen[0].url.params) == {"algoClOrdId": STOP_ID}


async def test_a_fired_stop_names_the_orders_it_placed() -> None:
    fired = _algo_row(state="effective", actualSz="0.01", ordIdList=["777"])
    client, _ = _client(_ok(fired))

    stop = await client.algo_order(STOP_ID)

    assert stop is not None
    assert stop.state == "effective"
    assert stop.order_ids == ("777",)
    assert stop.actual_size == Decimal("0.01")


async def test_a_cancelled_or_unknown_stop_is_none_only_on_51603() -> None:
    client, _ = _client(
        httpx.Response(200, json={"code": "51603", "msg": "Order does not exist", "data": []})
    )

    assert await client.algo_order(STOP_ID) is None


async def test_any_other_failure_of_the_algo_lookup_is_an_error() -> None:
    client, _ = _client(httpx.Response(200, json={"code": "50013", "msg": "busy", "data": []}))

    with pytest.raises(OkxApiError) as caught:
        await client.algo_order(STOP_ID)

    assert caught.value.code == "50013"


async def test_algo_history_reads_a_fired_stop_by_algo_id() -> None:
    client, seen = _client(_ok(_algo_row(state="effective", actualSz="0.01", ordIdList=["777"])))

    stop = await client.algo_history("1700000000000000001")

    assert stop is not None
    assert stop.order_ids == ("777",)
    assert seen[0].url.path == "/api/v5/trade/orders-algo-history"
    assert dict(seen[0].url.params) == {
        "ordType": "conditional",
        "algoId": "1700000000000000001",
    }


async def test_algo_history_with_no_row_is_none() -> None:
    client, _ = _client(_ok())

    assert await client.algo_history("1") is None


async def test_pending_stops_lists_the_conditional_orders_of_the_instrument() -> None:
    client, seen = _client(_ok(_algo_row(), _algo_row(algoClOrdId="a" * 32)))

    stops = await client.pending_stops(INST)

    assert [stop.algo_client_order_id for stop in stops] == [STOP_ID, "a" * 32]
    assert seen[0].url.path == "/api/v5/trade/orders-algo-pending"
    assert dict(seen[0].url.params) == {"ordType": "conditional", "instId": INST}


async def test_no_pending_stops_is_an_empty_list() -> None:
    client, _ = _client(_ok())

    assert await client.pending_stops(INST) == []


# --- requests are signed ------------------------------------------------------------------


async def test_every_request_is_signed_with_the_passphrase() -> None:
    client, seen = _client(_ok({"instId": INST, "markPx": "56.23"}))

    await client.mark_price(INST)

    assert seen[0].headers["OK-ACCESS-KEY"] == "FAKE-KEY"
    assert seen[0].headers["OK-ACCESS-PASSPHRASE"] == "FAKE-PASS"
    assert seen[0].headers["OK-ACCESS-SIGN"]


# --- factory -----------------------------------------------------------------------------


async def test_the_factory_yields_a_trade_client_for_the_credentials() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    async with trade_client(settings, CREDENTIALS, FrozenClock()) as client:
        assert isinstance(client, OkxTradeClient)
