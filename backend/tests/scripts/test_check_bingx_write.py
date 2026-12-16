"""The BingX write probe (bingx BX.5), against a scripted BingX: no real credential (rule 1).

The probe opens and closes a REAL one-way short on a real account. What these tests pin is what
keeps that safe: nothing is written in a preview or behind a refusal, the writes go in the order
and with the parameters the venue needs (the stop travels as JSON with a numeric ``stopPrice``),
an opening is never retried, whatever fails after it was sent ends in a reduce-only close or in
the words CLOSE BY HAND / CANCEL BY HAND, the settings are put back, and nothing printed carries an
id, an IP or an unredacted venue message.
"""

import json
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from check_bingx_write import args_refusal, run_write_probe

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError

SYMBOL = "SOL-USDT"
CALLER_IP = "203.0.113.7"
NOW = 1_800_000_000_000
FILL_ORDER_IDS = ("1800000000000000101", "1800000000000000102")
FILL_TRADE_ID = 1_234_567_890_123
BASE = "/openApi/swap"
ORDER = f"{BASE}/v2/trade/order"
MARGIN = f"{BASE}/v2/trade/marginType"
LEVERAGE = f"{BASE}/v2/trade/leverage"
POSITIONS = f"{BASE}/v2/user/positions"
OPEN_ORDERS = f"{BASE}/v2/trade/openOrders"
FILLS = f"{BASE}/v2/trade/allFillOrders"

Call = tuple[str, str, dict[str, str]]


class FakeBingx:
    """A BingX that keeps the state the probe reads back, and records every call."""

    def __init__(
        self,
        *,
        dual: Any = "false",
        margin: str = "CROSSED",
        leverage: int = 5,
        short_leverage: int | None = None,
        position: str | None = None,
        orders: list[dict[str, Any]] | None = None,
        api_open: str = "true",
        status: int = 1,
        available: str = "100",
        mark: str = "100.5",
        min_qty: str = "0.04",
        min_usdt: str = "2",
        quantity_precision: int = 2,
        price_precision: int = 2,
        dup: str = "refuse",
        opening_error: str | None = None,
        cancel_fails: bool = False,
        stop_survives: bool = False,
        close_works: bool = True,
        leverage_sticks: bool = True,
        flat_as_zero_row: bool = False,
        position_lag: int = 0,
        lookup_fails: bool = False,
        bare_position_row: bool = False,
        fee_field: str = "fee",
    ) -> None:
        # ``fee_field``: the name a fill gives its fee. The first live run (2026-12-16) could not
        # read ``fee`` as a number, so the probe must not depend on that name.
        self.fee_field = fee_field
        self.bare_position_row = bare_position_row
        # ``position_lag``: how many position reads after the opening still answer nothing, the
        # lag CLAUDE.md records for Binance ("a lookup lags the write"). ``lookup_fails``: the
        # order lookup answers 109421 even for a booked order.
        self.position_lag = position_lag
        self.lookup_fails = lookup_fails
        self._lagging = 0
        self.dual = dual
        self.margin = margin
        self.long_leverage = leverage
        self.short_leverage = leverage if short_leverage is None else short_leverage
        self.position = Decimal(position) if position is not None else None
        self.orders = list(orders or [])
        self.api_open = api_open
        self.status = status
        self.available = available
        self.mark = mark
        self.min_qty = min_qty
        self.min_usdt = min_usdt
        self.quantity_precision = quantity_precision
        self.price_precision = price_precision
        self.dup = dup
        self.opening_error = opening_error
        self.cancel_fails = cancel_fails
        self.stop_survives = stop_survives
        self.close_works = close_works
        self.leverage_sticks = leverage_sticks
        self.flat_as_zero_row = flat_as_zero_row
        self.calls: list[Call] = []
        self.book: list[dict[str, Any]] = []
        self._next_id = 1_800_000_000_000_000_001

    # -- helpers the tests read -------------------------------------------------------------

    def writes(self) -> list[Call]:
        return [call for call in self.calls if call[0] != "GET"]

    def order_posts(self) -> list[dict[str, str]]:
        return [p for m, path, p in self.calls if m == "POST" and path == ORDER]

    # -- the venue --------------------------------------------------------------------------

    async def public(self, path: str, params: dict[str, str]) -> Any:
        self.calls.append(("GET", path, dict(params)))
        if path.endswith("/quote/contracts"):
            return [
                {"symbol": "BTC-USDT", "status": 1, "apiStateOpen": "true"},
                {
                    "symbol": SYMBOL,
                    "status": self.status,
                    "apiStateOpen": self.api_open,
                    "quantityPrecision": self.quantity_precision,
                    "pricePrecision": self.price_precision,
                    "tradeMinQuantity": self.min_qty,
                    "tradeMinUSDT": self.min_usdt,
                },
            ]
        if path.endswith("/quote/premiumIndex"):
            return {"symbol": params["symbol"], "markPrice": self.mark}
        raise AssertionError(f"unexpected public call {path}")

    async def signed(self, method: str, path: str, params: dict[str, str]) -> Any:
        self.calls.append((method, path, dict(params)))
        if method == "GET":
            return self._read(path, params)
        if method == "DELETE":
            return self._cancel(params)
        if path == MARGIN:
            self.margin = params["marginType"]
            return {"symbol": params["symbol"], "marginType": self.margin}
        if path == LEVERAGE:
            if self.leverage_sticks:
                self.long_leverage = self.short_leverage = int(params["leverage"])
            return {"leverage": int(params["leverage"])}
        return self._place(params)

    def _read(self, path: str, params: dict[str, str]) -> Any:
        if path.endswith("/positionSide/dual"):
            return {"dualSidePosition": self.dual}
        if path == MARGIN:
            return {"marginType": self.margin}
        if path == LEVERAGE:
            return {
                "longLeverage": self.long_leverage,
                "shortLeverage": self.short_leverage,
                "maxLongLeverage": 300,
                "maxShortLeverage": 300,
            }
        if path == POSITIONS:
            if self.bare_position_row:
                return [{"symbol": SYMBOL, "positionSide": "SHORT"}]
            if self.position is not None and self.position != 0:
                if self._lagging > 0:
                    self._lagging -= 1
                    return []
                return [
                    {
                        "symbol": SYMBOL,
                        "positionId": "987654321098765432",
                        "positionSide": "SHORT",
                        "isolated": True,
                        "positionAmt": str(self.position),
                        "avgPrice": "100.5",
                        "leverage": self.long_leverage,
                        "unrealizedProfit": "-0.01",
                    }
                ]
            if self.flat_as_zero_row:
                return [{"symbol": SYMBOL, "positionAmt": "0", "positionSide": "SHORT"}]
            return []
        if path == OPEN_ORDERS:
            return {"orders": list(self.orders)}
        if path == ORDER:
            if self.lookup_fails:
                raise BingxApiError("109421 order not exist", code="109421")
            return {"order": self._lookup(params)}
        if path.endswith("/v3/user/balance"):
            return [
                {"asset": "USDC", "balance": "0", "equity": "0", "availableMargin": "0"},
                {
                    "asset": "USDT",
                    "balance": "50",
                    "equity": "49.99",
                    "availableMargin": self.available,
                    "unrealizedProfit": "-0.01",
                },
            ]
        if path == FILLS:
            if "orderId" not in params:
                return {
                    "fill_orders": [
                        self._fill(FILL_ORDER_IDS[0], "SELL"),
                        self._fill(FILL_ORDER_IDS[1], "BUY"),
                    ]
                }
            opening = params["orderId"] == str(self.book[0]["orderId"])
            return {"fill_orders": [self._fill(params["orderId"], "SELL" if opening else "BUY")]}
        raise AssertionError(f"unexpected read {path}")

    def _fill(self, order_id: str, side: str) -> dict[str, Any]:
        return {
            "orderId": order_id,
            "tradeId": FILL_TRADE_ID,
            "symbol": SYMBOL,
            "side": side,
            "price": "100.5",
            "qty": "0.04",
            "realizedPnl": "0",
            self.fee_field: "-0.002",
            "time": NOW,
        }

    def _lookup(self, params: dict[str, str]) -> dict[str, Any]:
        for row in self.book:
            if params.get("clientOrderId", "").lower() == row["clientOrderId"] or (
                "orderId" in params and params["orderId"] == str(row["orderId"])
            ):
                return row
        raise BingxApiError("109421 order not exist", code="109421")

    def _place(self, params: dict[str, str]) -> Any:
        closing = "reduceOnly" in params
        if not closing:
            if self.opening_error == "before":
                raise BingxApiError("109500 Internal server error", code="109500")
        elif self.dup == "refuse" and params["clientOrderId"].lower() in {
            row["clientOrderId"] for row in self.book
        }:
            raise BingxApiError(f"101481 duplicate client order id from {CALLER_IP}", code="101481")
        row = {
            "orderId": self._next_id,
            "clientOrderId": params["clientOrderId"].lower(),
            "status": "FILLED",
            "executedQty": params["quantity"],
            "avgPrice": "100.5",
            "type": "MARKET",
        }
        self._next_id += 1
        self.book.append(row)
        if closing:
            if self.close_works:
                self.position = None
                if not self.stop_survives:
                    self.orders = []
        else:
            self.position = -Decimal(params["quantity"])
            self._lagging = self.position_lag
            stop = json.loads(params["stopLoss"])
            self.orders = [
                {
                    "symbol": SYMBOL,
                    "orderId": self._next_id,
                    "type": stop["type"],
                    "stopPrice": str(stop["stopPrice"]),
                    "workingType": stop["workingType"],
                    "clientOrderId": "",
                }
            ]
            self._next_id += 1
            if self.opening_error == "after":
                raise BingxApiError("109500 Internal server error", code="109500")
        return {"order": row}

    def _cancel(self, params: dict[str, str]) -> Any:
        if self.cancel_fails:
            raise BingxApiError("100500 System busy", code="100500")
        self.orders = [o for o in self.orders if str(o["orderId"]) != params["orderId"]]
        return {"order": {"orderId": params["orderId"], "status": "CANCELLED"}}


async def _no_sleep(_seconds: float) -> None:
    return None


async def _ipv6_present() -> str:
    return "present"


def _ids() -> Any:
    counter = iter(range(1, 100))
    return lambda: str(UUID(int=next(counter)))


async def _run(venue: FakeBingx, **over: Any) -> int:
    args: dict[str, Any] = {
        "symbol": SYMBOL,
        "leverage": 2,
        "distance": Decimal("0.30"),
        "confirm": True,
        "ipv6_check": _ipv6_present,
        "sleep": _no_sleep,
        "now_ms": lambda: NOW,
        "new_id": _ids(),
    }
    args.update(over)
    return await run_write_probe(venue, **args)


# -- preview ------------------------------------------------------------------------------------


async def test_without_confirm_it_sends_only_gets_and_says_preview_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx()

    assert await _run(venue, confirm=False) == 0

    out = capsys.readouterr().out
    assert venue.writes() == []
    assert len(venue.calls) > 5
    assert "PREVIEW ONLY" in out
    assert "IPv6 route to BingX: present" in out
    assert "mark price: 100.5" in out
    assert "apiStateOpen=true" in out
    assert "dualSidePosition=false" in out
    assert "marginType=CROSSED" in out
    assert "longLeverage=5" in out
    assert "availableMargin=100" in out


# -- refusals -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"dual": "true"}, "hedge mode"),
        ({"dual": True}, "hedge mode"),
        ({"position": "-0.04"}, "position on"),
        ({"orders": [{"symbol": SYMBOL, "orderId": 1, "type": "LIMIT"}]}, "open order on"),
        ({"api_open": "false"}, "apiStateOpen"),
        ({"status": 25}, "status 25"),
        ({"available": "1"}, "available margin"),
    ],
)
async def test_confirm_writes_nothing_behind_a_refusal(
    over: dict[str, Any], reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    venue = FakeBingx(**over)

    assert await _run(venue) == 1

    assert venue.writes() == []
    assert reason in capsys.readouterr().err


# -- the happy path -----------------------------------------------------------------------------


async def test_the_writes_go_in_order_with_the_parameters_the_venue_needs() -> None:
    venue = FakeBingx()

    assert await _run(venue) == 0

    assert [(m, p) for m, p, _ in venue.writes()] == [
        ("POST", MARGIN),
        ("POST", LEVERAGE),
        ("POST", ORDER),
        ("POST", ORDER),
        ("POST", ORDER),
        ("POST", LEVERAGE),
        ("POST", MARGIN),
    ]
    writes = [params for _, _, params in venue.writes()]
    assert writes[0] == {"symbol": SYMBOL, "marginType": "ISOLATED"}
    assert writes[1] == {"symbol": SYMBOL, "side": "BOTH", "leverage": "2"}
    opening = writes[2]
    stop = json.loads(opening.pop("stopLoss"))
    assert opening == {
        "symbol": SYMBOL,
        "side": "SELL",
        "positionSide": "BOTH",
        "type": "MARKET",
        "quantity": "0.04",
        "clientOrderId": str(UUID(int=1)),
    }
    assert stop == {"type": "STOP_MARKET", "stopPrice": 130.65, "workingType": "MARK_PRICE"}
    assert isinstance(stop["stopPrice"], float)
    assert writes[5] == {"symbol": SYMBOL, "side": "BOTH", "leverage": "5"}
    assert writes[6] == {"symbol": SYMBOL, "marginType": "CROSSED"}


async def test_an_account_already_isolated_at_the_leverage_is_not_written_to() -> None:
    venue = FakeBingx(margin="ISOLATED", leverage=2)

    assert await _run(venue) == 0

    assert [p for _, p, _ in venue.writes()] == [ORDER, ORDER, ORDER]


@pytest.mark.parametrize(
    ("over", "quantity"),
    [
        ({}, "0.04"),  # the minimum quantity binds: 0.04 * 100.5 = 4.02 >= 2.2
        ({"min_usdt": "10"}, "0.11"),  # the minimum notional binds: 11 / 100.5 = 0.1095 -> 0.11
        ({"min_usdt": "5", "min_qty": "0.01", "mark": "300"}, "0.02"),  # 0.01833 rounds UP
        ({"quantity_precision": 0, "min_qty": "11", "min_usdt": "2", "mark": "0.5"}, "11"),
        ({"quantity_precision": 0, "min_qty": "1", "min_usdt": "2", "mark": "0.5"}, "5"),
    ],
)
async def test_the_size_is_the_smallest_step_meeting_both_minimums(
    over: dict[str, Any], quantity: str
) -> None:
    venue = FakeBingx(**over)

    assert await _run(venue) == 0

    assert venue.order_posts()[0]["quantity"] == quantity


async def test_the_stop_is_above_the_mark_and_rounded_to_the_price_precision() -> None:
    venue = FakeBingx(mark="100.333")

    assert await _run(venue) == 0

    stop = json.loads(venue.order_posts()[0]["stopLoss"])
    assert stop["stopPrice"] == 130.43


async def test_the_distance_sets_the_stop() -> None:
    venue = FakeBingx(mark="100")

    assert await _run(venue, distance=Decimal("0.10")) == 0

    assert json.loads(venue.order_posts()[0]["stopLoss"])["stopPrice"] == 110.0


async def test_it_reads_everything_the_findings_ask_for_and_prints_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx()

    assert await _run(venue) == 0

    out = capsys.readouterr().out
    assert "status=FILLED executedQty=0.04 avgPrice=100.5" in out
    assert "client id echoed lowercased: yes" in out
    assert "positionSide=SHORT amt=negative isolated=True leverage=2" in out
    assert "type=STOP_MARKET stopPrice=130.65 (as sent) workingType=MARK_PRICE" in out
    assert "client id: absent" in out
    assert "balance=50 equity=49.99 unrealizedProfit=-0.01" in out
    assert "positions after the close: list of 0 rows (flat)" in out
    reads = [p for m, p, _ in venue.calls if m == "GET"]
    assert OPEN_ORDERS in reads


@pytest.mark.parametrize(
    ("flat_as_zero_row", "shown"),
    [(False, "list of 0 rows (flat)"), (True, "1 row(s), positionAmt=0 (flat)")],
)
async def test_it_prints_how_a_flat_position_reads(
    flat_as_zero_row: bool, shown: str, capsys: pytest.CaptureFixture[str]
) -> None:
    venue = FakeBingx(flat_as_zero_row=flat_as_zero_row)

    assert await _run(venue) == 0

    assert f"positions after the close: {shown}" in capsys.readouterr().out


async def test_the_fills_of_both_orders_are_read_in_a_window_around_the_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx()

    assert await _run(venue) == 0

    fills = [p for m, path, p in venue.calls if m == "GET" and path == FILLS]
    assert len(fills) == 2
    assert {f["orderId"] for f in fills} == {str(row["orderId"]) for row in venue.book[:2]}
    for params in fills:
        assert params["symbol"] == SYMBOL
        assert params["tradingUnit"] == "COIN"
        assert params["startTs"] == str(NOW - 60_000)
        assert params["endTs"] == str(NOW + 60_000)
    out = capsys.readouterr().out
    for side in ("SELL", "BUY"):
        assert (
            "  fill: fee=-0.002 orderId=<19 chars> price=100.5 qty=0.04 realizedPnl=0 "
            f"side={side} symbol=SOL-USDT time={NOW} tradeId=<13 chars>"
        ) in out


async def test_a_fill_is_printed_as_the_venue_names_it_and_never_parsed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The first live run stopped on a fill whose ``fee`` was not a number: a fill is now
    printed field by field as BingX names it, so an unexpected name cannot end the run."""
    venue = FakeBingx(fee_field="commission")

    assert await _run(venue) == 0

    out = capsys.readouterr().out
    assert "  fill: commission=-0.002 orderId=<19 chars> price=100.5" in out


# -- reading fills only -------------------------------------------------------------------------


async def test_fills_mode_reads_the_symbols_recent_fills_and_nothing_else(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx()

    assert await _run(venue, confirm=False, fills_minutes=90) == 0

    assert venue.calls == [
        (
            "GET",
            FILLS,
            {
                "symbol": SYMBOL,
                "tradingUnit": "COIN",
                "startTs": str(NOW - 90 * 60_000),
                "endTs": str(NOW),
            },
        )
    ]
    out = capsys.readouterr().out
    assert "2 fill(s) on SOL-USDT in the last 90 minutes" in out
    assert (
        "  fill: fee=-0.002 orderId=<19 chars> price=100.5 qty=0.04 realizedPnl=0 side=BUY" in out
    )
    for order_id in FILL_ORDER_IDS:
        assert order_id not in out
    assert str(FILL_TRADE_ID) not in out


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"confirm": True, "fills_minutes": 60}, "--fills reads only"),
        ({"confirm": False, "fills_minutes": 0}, "between 1 and 10080"),
        ({"confirm": False, "fills_minutes": 10081}, "between 1 and 10080"),
    ],
)
async def test_fills_mode_refuses_confirm_and_a_window_out_of_range(
    capsys: pytest.CaptureFixture[str], over: dict[str, Any], why: str
) -> None:
    venue = FakeBingx()

    assert await _run(venue, **over) == 1

    assert venue.calls == []
    assert why in capsys.readouterr().err


# -- the duplicate client order id --------------------------------------------------------------


async def test_a_refused_duplicate_is_recorded_and_the_close_is_sent_with_a_fresh_id(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(dup="refuse")

    assert await _run(venue) == 0

    opening, first, second = venue.order_posts()
    assert first["clientOrderId"] == opening["clientOrderId"]
    assert second["clientOrderId"] != opening["clientOrderId"]
    for close in (first, second):
        assert close["side"] == "BUY"
        assert close["reduceOnly"] == "true"
        assert close["positionSide"] == "BOTH"
        assert close["type"] == "MARKET"
        assert "stopLoss" not in close
    out = capsys.readouterr().out
    assert "reused client order id REFUSED: 101481" in out
    assert CALLER_IP not in out
    assert venue.position is None


async def test_an_accepted_duplicate_is_the_close_and_no_second_close_is_sent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(dup="accept")

    assert await _run(venue) == 0

    assert len(venue.order_posts()) == 2
    assert "BingX does not refuse a reused client order id" in capsys.readouterr().out
    assert venue.position is None


# -- the stop -----------------------------------------------------------------------------------


async def test_a_stop_that_still_rests_after_the_close_is_cancelled_by_its_order_id() -> None:
    venue = FakeBingx(stop_survives=True)

    assert await _run(venue) == 0

    deletes = [call for call in venue.calls if call[0] == "DELETE"]
    assert len(deletes) == 1
    _, path, params = deletes[0]
    assert path == ORDER
    assert params == {"symbol": SYMBOL, "orderId": "1800000000000000002"}
    assert venue.orders == []


async def test_a_stop_that_cannot_be_cancelled_says_cancel_by_hand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(stop_survives=True, cancel_fails=True)

    assert await _run(venue) == 1

    assert "CANCEL BY HAND" in capsys.readouterr().err


# -- failures after the opening was sent --------------------------------------------------------


async def test_an_opening_with_an_unknown_outcome_is_never_repeated_and_a_position_is_closed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(opening_error="after")

    assert await _run(venue) == 1

    posts = venue.order_posts()
    openings = [p for p in posts if "reduceOnly" not in p]
    closes = [p for p in posts if "reduceOnly" in p]
    assert len(openings) == 1
    assert len(closes) == 1
    assert closes[0]["side"] == "BUY"
    assert closes[0]["reduceOnly"] == "true"
    assert closes[0]["clientOrderId"] != openings[0]["clientOrderId"]
    assert closes[0]["quantity"] == "0.04"
    assert venue.position is None
    assert venue.orders == []
    assert "109500" in capsys.readouterr().err


async def test_an_opening_refused_with_a_busy_code_is_an_unknown_outcome_and_closes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """109500 may come after the work was done (bingx BX.4): with no position to read and no
    order to find, the probe cannot tell "never reached BingX" from "not visible yet", so it
    sends nothing more and says to look by hand."""
    venue = FakeBingx(opening_error="before")

    assert await _run(venue) == 1

    assert len(venue.order_posts()) == 1
    assert venue.position is None
    assert "CLOSE BY HAND" in capsys.readouterr().err


async def test_a_position_row_without_an_amount_is_not_read_as_flat(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(bare_position_row=True)

    assert await _run(venue) == 1

    assert venue.writes() == []
    assert "positionAmt is not a number" in capsys.readouterr().err


def _writes_after_the_opening(venue: FakeBingx) -> list[Call]:
    writes = venue.writes()
    first = next(i for i, (_m, path, p) in enumerate(writes) if path == ORDER and "stopLoss" in p)
    return writes[first + 1 :]


async def test_a_position_that_shows_late_after_an_unknown_opening_is_found_and_closed() -> None:
    venue = FakeBingx(opening_error="after", position_lag=1)

    assert await _run(venue) == 1

    openings = [p for p in venue.order_posts() if "reduceOnly" not in p]
    closes = [p for p in venue.order_posts() if p.get("reduceOnly") == "true"]
    assert len(openings) == 1
    assert len(closes) == 1
    assert venue.position is None


async def test_a_position_that_shows_late_after_an_acknowledged_opening_is_found_and_closed() -> (
    None
):
    venue = FakeBingx(position_lag=2)

    assert await _run(venue) == 1

    assert len([p for p in venue.order_posts() if "reduceOnly" not in p]) == 1
    assert venue.position is None


async def test_an_opening_that_cannot_be_seen_either_way_keeps_its_stop_and_says_close_by_hand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Neither the position nor the order reads yet: the stop is the only protection a position
    that may exist has, so it is left resting, and nothing is put back under it."""
    venue = FakeBingx(opening_error="after", position_lag=99, lookup_fails=True)

    assert await _run(venue) == 1

    assert "CLOSE BY HAND" in capsys.readouterr().err
    assert venue.position is not None
    assert [o["type"] for o in venue.orders] == ["STOP_MARKET"]
    assert _writes_after_the_opening(venue) == []


async def test_a_position_that_is_not_flat_after_the_safety_close_says_close_by_hand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(opening_error="after", close_works=False)

    assert await _run(venue) == 1

    assert "CLOSE BY HAND" in capsys.readouterr().err
    assert len([p for p in venue.order_posts() if "reduceOnly" not in p]) == 1


async def test_a_read_failing_after_the_opening_closes_the_position() -> None:
    venue = FakeBingx()

    async def broken(method: str, path: str, params: dict[str, str]) -> Any:
        if method == "GET" and path == OPEN_ORDERS and venue.position is not None:
            venue.calls.append((method, path, dict(params)))
            raise BingxApiError("GET failed: ReadTimeout")
        return await original(method, path, params)

    original = venue.signed
    venue.signed = broken  # type: ignore[method-assign]

    assert await _run(venue) == 1

    closes = [p for p in venue.order_posts() if "reduceOnly" in p]
    assert len(closes) == 1
    assert venue.position is None


# -- the settings are put back ------------------------------------------------------------------


async def test_settings_are_put_back_after_a_failure_too() -> None:
    venue = FakeBingx(opening_error="after")

    assert await _run(venue) == 1

    restores = venue.writes()[-2:]
    assert restores[0] == ("POST", LEVERAGE, {"symbol": SYMBOL, "side": "BOTH", "leverage": "5"})
    assert restores[1] == ("POST", MARGIN, {"symbol": SYMBOL, "marginType": "CROSSED"})
    assert venue.margin == "CROSSED"
    assert venue.long_leverage == 5


async def test_a_leverage_that_does_not_read_back_refuses_the_opening_and_restores(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(leverage_sticks=False)

    assert await _run(venue) == 1

    assert venue.order_posts() == []
    assert venue.margin == "CROSSED"
    assert "did not read back" in capsys.readouterr().err


async def test_a_failed_restore_is_reported_and_not_raised(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx()
    original = venue.signed

    async def refusing(method: str, path: str, params: dict[str, str]) -> Any:
        if method == "POST" and path == MARGIN and params["marginType"] == "CROSSED":
            raise BingxApiError(f"100500 System busy {CALLER_IP}", code="100500")
        return await original(method, path, params)

    venue.signed = refusing  # type: ignore[method-assign]

    assert await _run(venue) == 1

    err = capsys.readouterr().err
    assert "RESTORE FAILED" in err
    assert CALLER_IP not in err


async def test_different_long_and_short_leverage_is_said_out_loud(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = FakeBingx(leverage=5, short_leverage=3)

    assert await _run(venue) == 0

    assert "long 5 and short 3 differed" in capsys.readouterr().out


# -- what is printed ----------------------------------------------------------------------------


async def test_no_id_or_address_is_printed(capsys: pytest.CaptureFixture[str]) -> None:
    venue = FakeBingx(stop_survives=True)

    assert await _run(venue) == 0

    captured = capsys.readouterr()
    everything = captured.out + captured.err
    for row in venue.book:
        assert str(row["orderId"]) not in everything
        assert row["clientOrderId"] not in everything
    assert "987654321098765432" not in everything
    assert "1800000000000000002" not in everything
    assert CALLER_IP not in everything
    assert "<19 chars>" in everything


# -- arguments ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("leverage", "distance"),
    [(0, "0.30"), (6, "0.30"), (2, "0.09"), (2, "0.51"), (2, "NaN")],
)
async def test_out_of_range_arguments_are_refused_before_any_request(
    leverage: int, distance: str
) -> None:
    venue = FakeBingx()

    assert await _run(venue, leverage=leverage, distance=Decimal(distance)) == 1

    assert venue.calls == []


@pytest.mark.parametrize(("leverage", "distance"), [(1, "0.10"), (5, "0.50"), (2, "0.30")])
def test_arguments_on_the_edge_are_accepted(leverage: int, distance: str) -> None:
    assert args_refusal(SYMBOL, leverage, Decimal(distance)) is None


def test_a_symbol_that_is_not_spelled_for_bingx_is_refused() -> None:
    assert args_refusal("SOLUSDT", 2, Decimal("0.30")) is not None
