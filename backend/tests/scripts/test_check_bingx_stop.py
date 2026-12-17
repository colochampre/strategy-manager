"""The BingX fired-stop probe (bingx BX.7), against a scripted BingX: no real credential (rule 1).

The probe opens the smallest long with its stop attached just under the mark, waits for ordinary
volatility to fire it, and records how a fired stop reads: the stop order read by its order id, the
raw row's field names, its fills, and how many fills the opening produced. What these tests pin:
nothing is sent without ``--confirm`` or behind a failed precondition; the stop sits where asked;
a stop that fires is read and never closed over; one that does not fire in time is closed at
market, its stop cancelled if it still rests, and the run says so; and the safety net still runs
when something fails or the run is interrupted. Nothing printed carries an id in full.
"""

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from check_bingx_stop import run_stop_probe
from check_bingx_write import BALANCE, CONTRACTS, ORDER

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.instrument import BingxContract
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    BingxFill,
    BingxLeverage,
    BingxOpenOrder,
    BingxOrder,
    BingxPlacedOrder,
    BingxPosition,
)

SYMBOL = "SOL-USDT"
NOW = 1_800_000_000_000
OPENING_ORDER_ID = "1800000000000000101"
STOP_ID = "1800000000000000555"
CLOSE_ORDER_ID = "1800000000000000303"
OTHER_ORDER_ID = "1900000000000000777"
MARK = Decimal("100")

Call = tuple[Any, ...]


class FakeBingx:
    """BingX as the probe uses it, both as the trade client and as the raw venue. It keeps the
    state the probe reads back and records every call."""

    def __init__(  # noqa: PLR0913 -- one switch per scripted behaviour
        self,
        *,
        dual: bool = False,
        margin: str = "ISOLATED",
        leverage: int = 2,
        held: str | None = None,
        other_order: bool = False,
        api_open: str = "true",
        available: str = "100",
        fire_after: int | None = 3,
        opening_fills: int = 1,
        no_stop: bool = False,
        stop_survives: bool = False,
        cancel_fails: bool = False,
        opening_raises: bool = False,
        positions_lag: int = 0,
        poll_fails_at: int | None = None,
        stop_fill_order: str = STOP_ID,
    ) -> None:
        self.stop_fill_order = stop_fill_order
        self.dual = dual
        self.margin = margin
        self.leverage_value = leverage
        self.pos = Decimal(held) if held is not None else Decimal(0)
        self.other_order = other_order
        self.api_open = api_open
        self.available = available
        self.fire_after = fire_after
        self.opening_fills = opening_fills
        self.no_stop = no_stop
        self.stop_survives = stop_survives
        self.cancel_fails = cancel_fails
        self.opening_raises = opening_raises
        self.lag_left = 0
        self.positions_lag = positions_lag
        self.poll_fails_at = poll_fails_at
        self.reads = 0
        self.stop_resting = False
        self.stop_fired = False
        self.stop_price = Decimal(0)
        self.opened_size = Decimal(0)
        self.opening_cid: str | None = None
        self.fill_book: dict[str, list[BingxFill]] = {}
        self.calls: list[Call] = []

    # -- helpers the tests read -------------------------------------------------------------

    def placed(self) -> list[Call]:
        return [call for call in self.calls if call[0] == "place"]

    def deletes(self) -> list[Call]:
        return [call for call in self.calls if call[0] == "raw" and call[1] == "DELETE"]

    def writes(self) -> list[Call]:
        return self.placed() + self.deletes()

    # -- the scripted venue -----------------------------------------------------------------

    def _fill(self, order_id: str, side: str, price: Decimal, size: Decimal) -> BingxFill:
        return BingxFill(
            order_id=order_id,
            symbol=SYMBOL,
            side=side,
            price=price,
            quantity=size,
            fee=size * price * Decimal("0.0005"),
            fee_currency="USDT",
            filled_ms=NOW + 1,
        )

    def _open(self, size: Decimal, stop_price: str | None) -> None:
        self.pos = size
        self.opened_size = size
        self.stop_price = Decimal(stop_price or 0)
        self.stop_resting = not self.no_stop
        self.lag_left = self.positions_lag
        part = size / self.opening_fills
        self.fill_book[OPENING_ORDER_ID] = [
            self._fill(OPENING_ORDER_ID, "BUY", MARK, part) for _ in range(self.opening_fills)
        ]

    def _fire(self) -> None:
        size, self.pos = self.pos, Decimal(0)
        self.stop_resting = False
        self.stop_fired = True
        self.fill_book[self.stop_fill_order] = [
            self._fill(self.stop_fill_order, "SELL", self.stop_price, size)
        ]

    async def contract(self, symbol: str) -> BingxContract:
        self.calls.append(("contract", symbol))
        return BingxContract.from_wire(_catalogue_row(self.api_open))

    async def mark_price(self, symbol: str) -> Decimal:
        self.calls.append(("mark", symbol))
        return MARK

    async def dual_side_position(self) -> bool:
        self.calls.append(("dual",))
        return self.dual

    async def margin_type(self, symbol: str) -> str:
        self.calls.append(("margin_type", symbol))
        return self.margin

    async def leverage(self, symbol: str) -> BingxLeverage:
        self.calls.append(("leverage", symbol))
        return BingxLeverage(Decimal(self.leverage_value), Decimal(self.leverage_value))

    async def positions(self, symbol: str | None = None) -> list[BingxPosition]:
        self.calls.append(("positions", symbol))
        if self.pos == 0:
            return []
        if self.lag_left > 0:
            self.lag_left -= 1
            return []
        self.reads += 1
        if self.poll_fails_at is not None and self.reads == self.poll_fails_at:
            raise BingxApiError("position read refused")
        if self.fire_after is not None and self.reads > self.fire_after and self.stop_resting:
            self._fire()
            return []
        return [BingxPosition(SYMBOL, "LONG", self.pos, True, Decimal(self.leverage_value))]

    async def open_orders(self, symbol: str) -> list[BingxOpenOrder]:
        self.calls.append(("open_orders", symbol))
        rows: list[BingxOpenOrder] = []
        if self.other_order:
            rows.append(BingxOpenOrder(OTHER_ORDER_ID, "", "LIMIT", "BUY", "BOTH", None, ""))
        if self.stop_resting:
            rows.append(
                BingxOpenOrder(
                    STOP_ID, "", "STOP_MARKET", "SELL", "BOTH", self.stop_price, "MARK_PRICE"
                )
            )
        return rows

    async def place_market(  # noqa: PLR0913 -- the client's own signature
        self,
        symbol: str,
        *,
        side: str,
        quantity: Decimal,
        client_order_id: str,
        reduce_only: bool,
        stop_price: str | None = None,
    ) -> BingxPlacedOrder:
        self.calls.append(("place", side, quantity, reduce_only, stop_price, client_order_id))
        if not reduce_only:
            self.opening_cid = client_order_id
            self._open(quantity, stop_price)
            if self.opening_raises:
                raise BingxApiError("the opening timed out")
            return BingxPlacedOrder(OPENING_ORDER_ID, client_order_id)
        closed, self.pos = self.pos, Decimal(0)
        if not self.stop_survives:
            self.stop_resting = False
        self.fill_book[CLOSE_ORDER_ID] = [
            self._fill(CLOSE_ORDER_ID, "SELL", Decimal("99.9"), closed)
        ]
        return BingxPlacedOrder(CLOSE_ORDER_ID, client_order_id)

    async def order(
        self, symbol: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> BingxOrder | None:
        self.calls.append(("order", client_order_id, order_id))
        if client_order_id is not None:
            if client_order_id != self.opening_cid:
                return None
            return BingxOrder(
                OPENING_ORDER_ID, client_order_id, "FILLED", "BUY", self.opened_size, MARK
            )
        if order_id == STOP_ID and self.stop_fired:
            return BingxOrder(STOP_ID, "", "FILLED", "SELL", self.opened_size, self.stop_price)
        if order_id == CLOSE_ORDER_ID:
            return BingxOrder(
                CLOSE_ORDER_ID, "", "FILLED", "SELL", self.opened_size, Decimal("99.9")
            )
        return None

    async def fills(
        self, symbol: str, order_id: str, *, start_ms: int, end_ms: int
    ) -> list[BingxFill]:
        self.calls.append(("fills", order_id, start_ms, end_ms))
        return list(self.fill_book.get(order_id, []))

    async def fills_in_window(self, symbol: str, *, start_ms: int, end_ms: int) -> list[BingxFill]:
        self.calls.append(("fills_in_window", start_ms, end_ms))
        return [fill for fills in self.fill_book.values() for fill in fills]

    async def public(self, path: str, params: dict[str, str]) -> Any:
        self.calls.append(("raw", "GET", path, dict(params)))
        if path == CONTRACTS:
            return [
                {**_catalogue_row("true"), "symbol": "BTC-USDT", "tradeMinQuantity": "0.0001"},
                _catalogue_row(self.api_open),
            ]
        raise AssertionError(f"unscripted public GET {path}")

    async def signed(self, method: str, path: str, params: dict[str, str]) -> Any:
        self.calls.append(("raw", method, path, dict(params)))
        if method == "GET" and path == BALANCE:
            return [{"asset": "USDT", "availableMargin": self.available}]
        if method == "GET" and path == ORDER:
            return {
                "order": {
                    "symbol": SYMBOL,
                    "orderId": STOP_ID,
                    "clientOrderId": "",
                    "status": "FILLED",
                    "type": "STOP_MARKET",
                    "side": "SELL",
                    "executedQty": str(self.opened_size),
                    "avgPrice": str(self.stop_price),
                    "stopPrice": str(self.stop_price),
                    "workingType": "MARK_PRICE",
                    "positionSide": "BOTH",
                    "time": NOW,
                    "updateTime": NOW + 1,
                }
            }
        if method == "DELETE" and path == ORDER:
            if self.cancel_fails:
                raise BingxApiError("cancel refused")
            self.stop_resting = False
            return {"order": {"orderId": params.get("orderId")}}
        raise AssertionError(f"unscripted signed {method} {path}")


def _catalogue_row(api_open: str) -> dict[str, Any]:
    return {
        "symbol": SYMBOL,
        "currency": "USDT",
        "status": 1,
        "apiStateOpen": api_open,
        "quantityPrecision": 2,
        "pricePrecision": 2,
        "tradeMinQuantity": "0.04",
        "tradeMinUSDT": "2",
    }


async def _no_sleep(_seconds: float) -> None:
    return None


def _ids() -> Any:
    counter = iter(range(1, 100))
    return lambda: str(UUID(int=next(counter)))


async def _run(
    fake: FakeBingx,
    *,
    confirm: bool = True,
    distance: str = "0.0015",
    wait_minutes: int = 15,
    symbol: str = SYMBOL,
    sleep: Any = _no_sleep,
) -> tuple[int, str]:
    lines: list[str] = []
    code = await run_stop_probe(
        fake,
        fake,
        symbol=symbol,
        confirm=confirm,
        distance=Decimal(distance),
        wait_minutes=wait_minutes,
        say=lines.append,
        sleep=sleep,
        now_ms=lambda: NOW,
        new_id=_ids(),
    )
    return code, "\n".join(lines)


def _assert_no_full_id(out: str) -> None:
    for ident in (OPENING_ORDER_ID, STOP_ID, CLOSE_ORDER_ID, OTHER_ORDER_ID):
        assert ident not in out
    for number in range(1, 6):
        assert str(UUID(int=number)) not in out


async def test_a_preview_reads_and_sends_nothing() -> None:
    fake = FakeBingx()

    code, out = await _run(fake, confirm=False)

    assert code == 0
    assert fake.writes() == []
    assert "PREVIEW" in out
    assert "wait up to 15 minutes" in out
    assert "99.85" in out
    assert "Add --confirm" in out


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"distance": "0.0001"}, "--distance"),
        ({"distance": "0.03"}, "--distance"),
        ({"wait_minutes": 0}, "--wait-minutes"),
        ({"wait_minutes": 61}, "--wait-minutes"),
        ({"symbol": "sol-usdt"}, "symbol"),
    ],
)
async def test_an_argument_out_of_bounds_is_refused_before_any_call(
    kwargs: dict[str, Any], reason: str
) -> None:
    fake = FakeBingx()

    code, out = await _run(fake, **kwargs)

    assert code == 1
    assert fake.calls == []
    assert reason in out


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ({"dual": True}, "hedge mode"),
        ({"margin": "CROSSED"}, "ISOLATED"),
        ({"held": "0.5"}, "already a position"),
        ({"other_order": True}, "already an open order"),
        ({"api_open": "false"}, "does not accept openings"),
        ({"available": "1"}, "80%"),
    ],
)
async def test_a_failed_precondition_refuses_with_its_reason_and_sends_nothing(
    setup: dict[str, Any], reason: str
) -> None:
    fake = FakeBingx(**setup)

    code, out = await _run(fake)

    assert code == 1
    assert reason in out
    assert fake.writes() == []
    assert not [call for call in fake.calls if call[0] in ("set_margin", "set_leverage")]
    assert not [call for call in fake.calls if call[0] == "raw" and call[1] == "POST"]


async def test_a_refusal_in_a_preview_is_named_and_still_sends_nothing() -> None:
    fake = FakeBingx(margin="CROSSED")

    code, out = await _run(fake, confirm=False)

    assert code == 0
    assert "would refuse" in out
    assert fake.writes() == []


async def test_a_fired_stop_is_read_by_its_order_id_and_nothing_closes_over_it() -> None:
    fake = FakeBingx()

    code, out = await _run(fake)

    assert code == 0
    # One opening, no close: the stop closed the position. 0.04 SOL is the smallest size and the
    # stop is 0.15% under the 100 mark.
    assert [call[1:5] for call in fake.placed()] == [("BUY", Decimal("0.04"), False, "99.85")]
    assert ("order", None, STOP_ID) in fake.calls
    stop_fill_reads = [call for call in fake.calls if call[:2] == ("fills", STOP_ID)]
    assert len(stop_fill_reads) == 1
    assert stop_fill_reads[0][2] == NOW - 60_000  # a window from just before the opening
    assert stop_fill_reads[0][3] >= NOW
    assert fake.deletes() == []
    assert "the stop fired" in out
    assert "the opening: one order, 1 fill(s)" in out
    assert "the stop: one order, 1 fill(s)" in out
    assert "the position reads flat" in out
    assert "no longer rests" in out
    # Fees 0.002 + 0.001997, and the price moved -0.006 on 0.04 SOL.
    assert "cost 0.009997 USDT" in out
    assert "STOP PROBE DONE" in out
    _assert_no_full_id(out)


async def test_a_fired_stop_with_no_fills_by_its_order_id_lists_the_window_by_order() -> None:
    # Whether a fired stop's fill carries the resting stop's order id is what BX.7 settles; when
    # it does not, the symbol's fills are listed, each named by whose order it is.
    fake = FakeBingx(stop_fill_order=OTHER_ORDER_ID)

    code, out = await _run(fake)

    assert code == 1
    assert "the stop: one order, 0 fill(s)" in out
    assert "PROBLEM: the fired stop produced no fills by its own order id" in out
    window_reads = [call for call in fake.calls if call[0] == "fills_in_window"]
    assert len(window_reads) == 1
    assert window_reads[0][1] == NOW - 60_000
    assert "the symbol's fills since the opening: 2" in out
    assert "the opening's order" in out
    assert f"another order <{len(OTHER_ORDER_ID)} chars>" in out
    assert fake.deletes() == []
    _assert_no_full_id(out)


async def test_the_raw_stop_row_prints_its_field_names_and_only_the_safe_values() -> None:
    fake = FakeBingx()

    _code, out = await _run(fake)

    names = [line for line in out.splitlines() if line.lstrip().startswith("raw order fields:")]
    assert len(names) == 1
    for name in ("status", "type", "side", "executedQty", "avgPrice", "stopPrice", "workingType"):
        assert name in names[0]
    assert "orderId" in names[0] and "clientOrderId" in names[0]
    assert "status=FILLED" in out
    assert "type=STOP_MARKET" in out
    assert "workingType=MARK_PRICE" in out
    assert "orderId=<19 chars>" in out
    assert "symbol=" not in out


async def test_several_fills_of_one_opening_are_counted() -> None:
    fake = FakeBingx(opening_fills=2)

    code, out = await _run(fake)

    assert code == 0
    assert "the opening: one order, 2 fill(s)" in out


async def test_a_stop_that_does_not_fire_in_time_is_closed_at_market_and_said() -> None:
    fake = FakeBingx(fire_after=None)

    code, out = await _run(fake, wait_minutes=1)

    assert code == 2
    assert [call[1:4] for call in fake.placed()] == [
        ("BUY", Decimal("0.04"), False),
        ("SELL", Decimal("0.04"), True),
    ]
    assert fake.pos == 0
    assert fake.stop_resting is False
    assert fake.deletes() == []  # the close removed the stop by itself
    assert "STOP DID NOT FIRE" in out
    assert "STOP PROBE DONE" not in out
    assert "cost" in out
    _assert_no_full_id(out)


async def test_a_stop_that_still_rests_after_the_close_is_cancelled_by_its_order_id() -> None:
    fake = FakeBingx(fire_after=None, stop_survives=True)

    code, out = await _run(fake, wait_minutes=1)

    assert code == 2
    assert [call[3] for call in fake.deletes()] == [{"symbol": SYMBOL, "orderId": STOP_ID}]
    assert fake.stop_resting is False
    assert "cancelled" in out
    assert "CANCEL BY HAND" not in out


async def test_a_stop_that_cannot_be_cancelled_says_cancel_by_hand() -> None:
    fake = FakeBingx(fire_after=None, stop_survives=True, cancel_fails=True)

    code, out = await _run(fake, wait_minutes=1)

    assert code == 1
    assert "CANCEL BY HAND" in out
    assert "STOP DID NOT FIRE" not in out


async def test_the_wait_polls_every_ten_seconds_for_the_minutes_asked() -> None:
    fake = FakeBingx(fire_after=None)
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)

    await _run(fake, wait_minutes=2, sleep=record)

    assert waits.count(10) == 12


async def test_a_stop_that_cannot_be_found_after_the_opening_closes_and_fails() -> None:
    fake = FakeBingx(no_stop=True)

    code, out = await _run(fake)

    assert code == 1
    assert [call[1:4] for call in fake.placed()] == [
        ("BUY", Decimal("0.04"), False),
        ("SELL", Decimal("0.04"), True),
    ]
    assert fake.pos == 0
    assert "stop" in out and "not resting" in out
    assert "STOP PROBE DONE" not in out


async def test_a_failure_while_waiting_closes_the_position_and_fails() -> None:
    fake = FakeBingx(fire_after=None, poll_fails_at=3)

    code, out = await _run(fake)

    assert code == 1
    assert [call[3] for call in fake.placed()] == [False, True]
    assert fake.pos == 0
    assert fake.stop_resting is False
    assert "FAILED" in out
    assert "STOP PROBE DONE" not in out


async def test_an_interrupted_wait_sends_the_close_before_the_interrupt_propagates() -> None:
    fake = FakeBingx(fire_after=None)

    async def interrupted(seconds: float) -> None:
        if seconds == 10:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _run(fake, sleep=interrupted)

    assert [call[3] for call in fake.placed()] == [False, True]
    assert fake.pos == 0
    assert fake.stop_resting is False


async def test_an_opening_with_an_unknown_outcome_is_never_repeated_and_the_position_closed() -> (
    None
):
    fake = FakeBingx(opening_raises=True)

    code, out = await _run(fake)

    assert code == 1
    assert [call[3] for call in fake.placed()] == [False, True]  # one opening, one close
    assert fake.pos == 0
    assert "FAILED" in out


async def test_an_empty_position_read_right_after_the_opening_is_not_taken_as_flat() -> None:
    fake = FakeBingx(positions_lag=2, fire_after=None)

    code, out = await _run(fake)

    assert code == 1
    assert [call[3] for call in fake.placed()] == [False, True]
    assert fake.pos == 0
    assert "CLOSE BY HAND" not in out
    # The opening was looked up by its client order id before the empty read was believed.
    assert ("order", str(UUID(int=1)), None) in fake.calls


async def test_an_opening_that_cannot_be_seen_keeps_its_stop_and_says_close_by_hand() -> None:
    fake = FakeBingx(positions_lag=1000, fire_after=None)

    code, out = await _run(fake)

    assert code == 1
    assert "CLOSE BY HAND" in out
    assert [call[3] for call in fake.placed()] == [False]
    assert fake.deletes() == []
    assert fake.stop_resting is True
