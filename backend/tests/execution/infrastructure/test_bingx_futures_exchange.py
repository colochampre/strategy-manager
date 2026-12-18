"""The live BingX futures ``ExchangePort`` adapter (BX.6.2).

Pinned here: the sizing (margin times leverage over the venue's mark, floored to the
contract's step, D1), the account's one-way mode read and never switched (D7), the margin type
and leverage made isolated and read back, the definitive-versus-ambiguous rule that decides
whether a failed order releases reserved capital (D8), the separation of "no fills yet" from
"no such order", and the stop that rides on the opening and is found again by symbol and side
(D4).

The symbol wears a different spelling on each side of the boundary: the alert says
``SOLUSDT.P`` and the venue is asked for ``SOL-USDT`` (D9). The client order id is the
attempt's dashed UUID, sent as it is (D2).
"""

import logging
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from strategy_manager.execution.application.ports import (
    CloseOrderSpec,
    ExchangeError,
    ExchangePort,
    LeverageConflict,
    LeverageNotApplied,
    MarginNotIsolated,
    OpenOrderSpec,
    OrderNotFound,
    OrderNotPlaceable,
    PlacedOrder,
    PositionAlreadyFlat,
    RestingStop,
    StopFired,
    StopNotResting,
    StopRests,
)
from strategy_manager.execution.domain.fill import Fill
from strategy_manager.execution.domain.futures_order import FuturesMarketOrder
from strategy_manager.execution.domain.order import MarketBuy, OrderSide
from strategy_manager.execution.domain.protective_stop import (
    PositionSide,
    ProtectiveStop,
    StopStatus,
)
from strategy_manager.execution.infrastructure.bingx_futures_exchange import (
    BingxFuturesExchangeAdapter,
    venue_symbol,
)
from strategy_manager.shared.domain.leverage import Leverage
from strategy_manager.shared.domain.money import Venue
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal
from strategy_manager.shared.infrastructure.bingx.instrument import BingxContract
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    MAX_FILL_WINDOW_MS,
    BingxFill,
    BingxLeverage,
    BingxOpenOrder,
    BingxOrder,
    BingxPlacedOrder,
    BingxPosition,
)

CLIENT_ORDER_ID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
ALERT_SYMBOL = "SOLUSDT.P"
VENUE_SYMBOL = "SOL-USDT"
MARK = Decimal("50")
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
NOW_MS = 1797422400000

# SOL as the live catalogue reports it: hundredths of a coin, a 0.04 minimum, 2 USDT minimum
# notional, a 0.001 price step (BX.1).
SOL = BingxContract(
    symbol=VENUE_SYMBOL,
    currency="USDT",
    status="1",
    api_state_open=True,
    quantity_precision=2,
    price_precision=3,
    min_quantity=Decimal("0.04"),
    min_notional=Decimal("2"),
)

HELD_ISOLATED = BingxPosition(
    symbol=VENUE_SYMBOL,
    side="LONG",
    amount=Decimal("5"),
    isolated=True,
    leverage=Decimal("10"),
)
HELD_CROSS = replace(HELD_ISOLATED, isolated=False)
HELD_UNKNOWN_MARGIN = replace(HELD_ISOLATED, isolated=None)


class FakeBingxClient:
    def __init__(
        self,
        *,
        contract: BingxContract = SOL,
        mark_price: Decimal = MARK,
        dual_side: bool = False,
        positions: list[BingxPosition] | None = None,
        margin_type: str = "ISOLATED",
        leverage: Decimal = Decimal("10"),
        short_leverage: Decimal | None = None,
        writes_apply: bool = True,
        raises: dict[str, Exception] | None = None,
        order: BingxOrder | None = None,
        stop_order: BingxOrder | None = None,
        open_orders: list[BingxOpenOrder] | None = None,
        fills: list[BingxFill] | None = None,
        order_fills: dict[str, list[BingxFill]] | None = None,
        window_orders: list[BingxOrder] | None = None,
    ) -> None:
        self._window_orders = window_orders or []
        self.order_window_reads: list[tuple[str, int, int]] = []
        self._contract = contract
        self._mark_price = mark_price
        self._dual_side = dual_side
        self._positions = positions or []
        self._margin_type = margin_type
        self._long = leverage
        self._short = leverage if short_leverage is None else short_leverage
        self._writes_apply = writes_apply
        self._raises = raises or {}
        self._order = order
        self._stop_order = stop_order
        self._open_orders = open_orders or []
        self._fills = fills or []
        self._order_fills = order_fills
        # Every call, in order: what proves that nothing is written before the size is known
        # to be placeable, and that an account setting is never switched.
        self.calls: list[str] = []
        self.orders: list[dict[str, Any]] = []
        self.order_lookups: list[tuple[str, str | None, str | None]] = []
        self.open_order_reads: list[str] = []
        self.fill_reads: list[tuple[str, str, int, int]] = []
        self.mark_reads: list[str] = []

    def _maybe_raise(self, name: str) -> None:
        self.calls.append(name)
        if name in self._raises:
            raise self._raises[name]

    async def contract(self, symbol: str) -> BingxContract:
        self._maybe_raise("contract")
        return self._contract

    async def mark_price(self, symbol: str) -> Decimal:
        self.mark_reads.append(symbol)
        self._maybe_raise("mark_price")
        return self._mark_price

    async def dual_side_position(self) -> bool:
        self._maybe_raise("dual_side_position")
        return self._dual_side

    async def positions(self, symbol: str | None = None) -> list[BingxPosition]:
        self._maybe_raise("positions")
        return self._positions

    async def margin_type(self, symbol: str) -> str:
        self._maybe_raise("margin_type")
        return self._margin_type

    async def leverage(self, symbol: str) -> BingxLeverage:
        self._maybe_raise("leverage")
        return BingxLeverage(long=self._long, short=self._short)

    async def set_margin_type(self, symbol: str, margin_type: str) -> None:
        self._maybe_raise(f"set_margin_type {margin_type}")
        if self._writes_apply:
            self._margin_type = margin_type

    async def set_leverage(self, symbol: str, leverage: Decimal) -> None:
        self._maybe_raise(f"set_leverage {leverage}")
        if self._writes_apply:
            self._long = leverage
            self._short = leverage

    async def place_market(  # noqa: PLR0913 -- the client's own keyword-only fields
        self,
        symbol: str,
        *,
        side: str,
        quantity: Decimal,
        client_order_id: str,
        reduce_only: bool,
        stop_price: str | None = None,
    ) -> BingxPlacedOrder:
        self._maybe_raise("place_market")
        self.orders.append(
            {
                "symbol": symbol,
                "side": side,
                "quantity": quantity,
                "client_order_id": client_order_id,
                "reduce_only": reduce_only,
                "stop_price": stop_price,
            }
        )
        return BingxPlacedOrder(order_id="BX-1", client_order_id=client_order_id)

    async def order(
        self, symbol: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> BingxOrder | None:
        self.order_lookups.append((symbol, client_order_id, order_id))
        self._maybe_raise("order")
        return self._order if client_order_id is not None else self._stop_order

    async def open_orders(self, symbol: str) -> list[BingxOpenOrder]:
        self.open_order_reads.append(symbol)
        self._maybe_raise("open_orders")
        return self._open_orders

    async def orders_in_window(
        self, symbol: str, *, start_ms: int, end_ms: int
    ) -> list[BingxOrder]:
        self.order_window_reads.append((symbol, start_ms, end_ms))
        self._maybe_raise("orders_in_window")
        return self._window_orders

    async def fills(
        self, symbol: str, order_id: str, *, start_ms: int, end_ms: int
    ) -> list[BingxFill]:
        self.fill_reads.append((symbol, order_id, start_ms, end_ms))
        self._maybe_raise("fills")
        if self._order_fills is not None:
            return self._order_fills.get(order_id, [])
        return self._fills


def _adapter(client: FakeBingxClient) -> BingxFuturesExchangeAdapter:
    return BingxFuturesExchangeAdapter(client, clock=lambda: NOW)  # type: ignore[arg-type]


def _open(
    side: OrderSide = OrderSide.BUY,
    granted: str = "100",
    leverage: int = 10,
    stop_loss_pct: str = "10",
) -> OpenOrderSpec:
    """10x by default: the fake's own leverage, so a test about something else writes none."""
    return OpenOrderSpec(
        client_order_id=CLIENT_ORDER_ID,
        symbol=ALERT_SYMBOL,
        side=side,
        # The alert's own price, far from the mark: it must size nothing (decision 35).
        granted=Decimal(granted),
        price=Decimal("1000"),
        stop_loss_pct=Decimal(stop_loss_pct),
        leverage=Leverage(leverage),
    )


def _opening(
    *, base_size: str = "20", stop_price: str | None = "45", side: OrderSide = OrderSide.BUY
) -> FuturesMarketOrder:
    return FuturesMarketOrder(
        client_order_id=CLIENT_ORDER_ID,
        symbol=VENUE_SYMBOL,
        side=side,
        base_size=Decimal(base_size),
        leverage=Decimal("10"),
        reduce_only=False,
        stop_price=None if stop_price is None else Decimal(stop_price),
    )


def _closing(base_size: str = "20", side: OrderSide = OrderSide.SELL) -> FuturesMarketOrder:
    return FuturesMarketOrder(
        client_order_id=CLIENT_ORDER_ID,
        symbol=VENUE_SYMBOL,
        side=side,
        base_size=Decimal(base_size),
        reduce_only=True,
    )


def _close_spec(base_size: str = "20", side: OrderSide = OrderSide.SELL) -> CloseOrderSpec:
    return CloseOrderSpec(
        client_order_id=CLIENT_ORDER_ID,
        symbol=ALERT_SYMBOL,
        side=side,
        base_size=Decimal(base_size),
    )


def _bingx_fill(
    order_id: str = "ORD-1",
    fee: str = "0.001345",
    price: str = "50",
    quantity: str = "20",
    filled_ms: int = 1787762883000,
) -> BingxFill:
    return BingxFill(
        order_id=order_id,
        symbol=VENUE_SYMBOL,
        side="BUY",
        price=Decimal(price),
        quantity=Decimal(quantity),
        fee=Decimal(fee),
        fee_currency="USDT",
        filled_ms=filled_ms,
    )


def _bingx_order(
    order_id: str = "ORD-1", side: str = "BUY", status: str = "FILLED", trigger: str = ""
) -> BingxOrder:
    return BingxOrder(
        order_id=order_id,
        client_order_id=CLIENT_ORDER_ID,
        status=status,
        side=side,
        executed_quantity=Decimal("20"),
        average_price=Decimal("50"),
        trigger_order_id=trigger,
    )


def _resting(
    order_id: str = "STOP-1", type_: str = "STOP_MARKET", side: str = "SELL"
) -> BingxOpenOrder:
    return BingxOpenOrder(
        order_id=order_id,
        client_order_id="",
        type=type_,
        side=side,
        position_side="BOTH",
        stop_price=Decimal("45"),
        working_type="MARK_PRICE",
    )


def _stop(venue_stop_id: str | None = "STOP-1") -> ProtectiveStop:
    return ProtectiveStop(
        id=uuid4(),
        execution_attempt_id=uuid4(),
        allocation_id=uuid4(),
        exchange="bingx",
        venue="usdt-m",
        symbol=ALERT_SYMBOL,
        position_side=PositionSide.LONG,
        stop_loss_pct=Decimal("10"),
        trigger_price=Decimal("45"),
        status=StopStatus.RESTING,
        venue_stop_id=venue_stop_id,
        client_stop_id=None,
    )


def _ambiguous_failures() -> list[BingxApiError]:
    return [
        BingxApiError("internal error", code="100500"),
        BingxApiError("busy", code="109500"),
        BingxApiError("connection reset"),
        BingxApiError("gateway", http_status=502),
        BingxApiError("internal", http_status=500, code="1"),
        BingxApiError("timeout", http_status=408),
        BingxApiError("throttled", http_status=429),
    ]


# --- identity ----------------------------------------------------------------------------


def test_the_adapter_is_live_and_serves_only_usdt_m_on_bingx() -> None:
    assert BingxFuturesExchangeAdapter.is_live is True
    assert BingxFuturesExchangeAdapter.exchange == "bingx"
    assert BingxFuturesExchangeAdapter.venues == frozenset({Venue.USDT_M.value})


def test_the_adapter_satisfies_the_exchange_port() -> None:
    port: ExchangePort = _adapter(FakeBingxClient())
    assert port.places_stop_after_fill is False


@pytest.mark.parametrize("spelled", ["SOLUSDT.P", "SOLUSDT"])
def test_the_alerts_and_the_ledgers_spellings_are_the_venues_hyphenated_one(
    spelled: str,
) -> None:
    assert venue_symbol(spelled) == "SOL-USDT"


# --- sizing ------------------------------------------------------------------------------


async def test_an_opening_is_margin_times_leverage_over_the_mark_in_the_base_coin() -> None:
    order = await _adapter(FakeBingxClient()).build_open_order(_open())

    assert isinstance(order, FuturesMarketOrder)
    # 100 * 10 / 50 = 20 SOL, with no contract multiplier (D1).
    assert order.base_size == Decimal("20")
    assert order.leverage == Decimal("10")
    assert order.reduce_only is False
    assert order.side is OrderSide.BUY
    # The venue's spelling on the order, the dashed id the system keeps.
    assert order.symbol == VENUE_SYMBOL
    assert order.client_order_id == CLIENT_ORDER_ID


async def test_the_size_is_floored_to_the_contracts_step_never_rounded_up() -> None:
    """100 * 10 / 30 = 33.333... SOL, floored to the two decimals SOL trades in (D1)."""
    client = FakeBingxClient(mark_price=Decimal("30"))

    order = await _adapter(client).build_open_order(_open())

    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("33.33")


async def test_the_leverage_actually_changes_the_size() -> None:
    client = FakeBingxClient(leverage=Decimal("5"))

    order = await _adapter(client).build_open_order(_open(leverage=5))

    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("10")


async def test_an_opening_is_sized_from_the_venues_mark_never_the_alerts_price() -> None:
    client = FakeBingxClient()

    order = await _adapter(client).build_open_order(_open())

    assert client.mark_reads == [VENUE_SYMBOL]
    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("20")


async def test_an_unreadable_mark_price_refuses_the_opening_rather_than_using_the_alerts() -> None:
    failure = BingxApiError("gateway", http_status=502)
    client = FakeBingxClient(raises={"mark_price": failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_an_unreadable_contract_propagates_so_the_job_retries() -> None:
    failure = BingxApiError("timeout")
    client = FakeBingxClient(raises={"contract": failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_grant_too_small_to_reach_one_step_is_refused_by_name() -> None:
    # 0.1 * 1 / 50 = 0.002 SOL, floored to 0.00 at two decimals.
    client = FakeBingxClient(leverage=Decimal("1"))

    with pytest.raises(OrderNotPlaceable) as caught:
        await _adapter(client).build_open_order(_open(granted="0.1", leverage=1))

    assert caught.value.symbol == VENUE_SYMBOL
    assert caught.value.size == Decimal(0)
    assert caught.value.minimum == Decimal("0.04")
    assert caught.value.step == Decimal("0.01")
    assert client.orders == []
    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_size_below_the_contracts_minimum_quantity_is_refused_by_name() -> None:
    client = FakeBingxClient(contract=replace(SOL, min_quantity=Decimal("30")))

    with pytest.raises(OrderNotPlaceable, match="at least 30"):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_size_below_the_minimum_notional_is_refused_by_name() -> None:
    client = FakeBingxClient(contract=replace(SOL, min_notional=Decimal("5000")))

    with pytest.raises(OrderNotPlaceable, match="notional of at least 5000"):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


@pytest.mark.parametrize(
    ("contract", "named"),
    [
        (replace(SOL, status="25"), "status 25"),
        (replace(SOL, api_state_open=False), "apiStateOpen false"),
        (replace(SOL, currency="USDC"), "USDC"),
    ],
)
async def test_a_contract_that_takes_no_openings_is_refused_before_anything_is_written(
    contract: BingxContract, named: str
) -> None:
    client = FakeBingxClient(contract=contract)

    with pytest.raises(OrderNotPlaceable) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value.symbol == VENUE_SYMBOL, named
    assert not any(call.startswith("set_") for call in client.calls), named
    assert client.orders == []


# --- the account's mode, read and never switched ------------------------------------------


async def test_a_hedged_account_is_refused_and_never_switched() -> None:
    client = FakeBingxClient(dual_side=True)

    with pytest.raises(MarginNotIsolated, match="interface"):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)
    assert client.orders == []


async def test_an_unreadable_position_mode_is_retried_not_refused() -> None:
    failure = BingxApiError("connection reset")
    client = FakeBingxClient(raises={"dual_side_position": failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_an_opening_refused_for_its_size_changes_no_setting() -> None:
    client = FakeBingxClient(leverage=Decimal("3"), margin_type="CROSSED")

    with pytest.raises(OrderNotPlaceable):
        await _adapter(client).build_open_order(_open(granted="0.1"))

    assert not any(call.startswith("set_") for call in client.calls)


# --- the margin type and the leverage, set then read back ---------------------------------


async def test_a_pair_already_isolated_at_the_chosen_leverage_writes_nothing() -> None:
    client = FakeBingxClient(leverage=Decimal("10"))

    await _adapter(client).build_open_order(_open(leverage=10))

    assert not any(call.startswith("set_") for call in client.calls)


async def test_another_leverage_is_set_then_read_back_then_sized_at() -> None:
    client = FakeBingxClient(leverage=Decimal("3"))

    order = await _adapter(client).build_open_order(_open(leverage=10))

    assert "set_leverage 10" in client.calls
    written = client.calls.index("set_leverage 10")
    assert "leverage" in client.calls[written + 1 :]
    assert "set_margin_type ISOLATED" not in client.calls
    assert isinstance(order, FuturesMarketOrder)
    assert order.leverage == Decimal("10")
    assert order.base_size == Decimal("20")


async def test_a_side_at_another_leverage_is_set_too() -> None:
    """One-way mode moves both sides together; a read where they differ is not 'applied'."""
    client = FakeBingxClient(leverage=Decimal("10"), short_leverage=Decimal("3"))

    await _adapter(client).build_open_order(_open(leverage=10))

    assert "set_leverage 10" in client.calls


async def test_a_cross_margin_pair_is_made_isolated_before_its_leverage_and_read_back() -> None:
    client = FakeBingxClient(margin_type="CROSSED", leverage=Decimal("3"))

    order = await _adapter(client).build_open_order(_open(leverage=10))

    margin = client.calls.index("set_margin_type ISOLATED")
    leverage = client.calls.index("set_leverage 10")
    assert margin < leverage
    assert "margin_type" in client.calls[margin + 1 :]
    assert isinstance(order, FuturesMarketOrder)


async def test_a_margin_type_the_venue_does_not_read_back_as_isolated_refuses_the_opening() -> None:
    client = FakeBingxClient(margin_type="CROSSED", writes_apply=False)

    with pytest.raises(MarginNotIsolated, match="CROSSED"):
        await _adapter(client).build_open_order(_open())

    assert client.orders == []


async def test_a_leverage_the_venue_does_not_read_back_refuses_the_opening() -> None:
    client = FakeBingxClient(leverage=Decimal("3"), writes_apply=False)

    with pytest.raises(LeverageNotApplied, match="read back at 3"):
        await _adapter(client).build_open_order(_open(leverage=10))

    assert client.orders == []


async def test_a_leverage_the_venue_refuses_ends_the_opening_definitively() -> None:
    client = FakeBingxClient(
        leverage=Decimal("3"),
        raises={"set_leverage 10": BingxApiError("leverage not allowed", code="100400")},
    )

    with pytest.raises(LeverageNotApplied) as caught:
        await _adapter(client).build_open_order(_open(leverage=10))

    assert "100400" in str(caught.value)


async def test_a_margin_type_the_venue_refuses_ends_the_opening_definitively() -> None:
    client = FakeBingxClient(
        margin_type="CROSSED",
        raises={"set_margin_type ISOLATED": BingxApiError("not allowed", code="100400")},
    )

    with pytest.raises(MarginNotIsolated) as caught:
        await _adapter(client).build_open_order(_open())

    assert "100400" in str(caught.value)
    assert not any(call.startswith("set_leverage") for call in client.calls)


@pytest.mark.parametrize("failure", _ambiguous_failures())
@pytest.mark.parametrize("failing_write", ["set_leverage 10", "set_margin_type ISOLATED"])
async def test_a_write_whose_outcome_is_unknown_is_retried_not_refused(
    failure: BingxApiError, failing_write: str
) -> None:
    client = FakeBingxClient(
        leverage=Decimal("3"), margin_type="CROSSED", raises={failing_write: failure}
    )

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).build_open_order(_open(leverage=10))

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_pair_held_at_another_leverage_is_a_conflict_and_nothing_is_written() -> None:
    client = FakeBingxClient(leverage=Decimal("3"), positions=[HELD_ISOLATED])

    with pytest.raises(LeverageConflict):
        await _adapter(client).build_open_order(_open(leverage=10))

    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_pair_held_at_the_same_leverage_opens_without_a_write() -> None:
    client = FakeBingxClient(leverage=Decimal("10"), positions=[HELD_ISOLATED])

    order = await _adapter(client).build_open_order(_open(leverage=10))

    assert isinstance(order, FuturesMarketOrder)
    assert not any(call.startswith("set_") for call in client.calls)


@pytest.mark.parametrize("held", [HELD_CROSS, HELD_UNKNOWN_MARGIN])
async def test_a_held_position_that_is_not_known_isolated_is_refused(
    held: BingxPosition,
) -> None:
    client = FakeBingxClient(positions=[held], margin_type="CROSSED")

    with pytest.raises(MarginNotIsolated):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_cross_margin_pair_held_is_never_switched_underneath_its_holder() -> None:
    client = FakeBingxClient(positions=[HELD_ISOLATED], margin_type="CROSSED")

    with pytest.raises(MarginNotIsolated):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


async def test_an_unreadable_position_refuses_the_opening_rather_than_assuming_flat() -> None:
    failure = BingxApiError("timeout")
    client = FakeBingxClient(raises={"positions": failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_setting_written_and_read_back_is_logged_with_what_changed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeBingxClient(leverage=Decimal("3"))

    with caplog.at_level(logging.INFO):
        await _adapter(client).build_open_order(_open(leverage=10))

    lines = [r.getMessage() for r in caplog.records if "leverage set" in r.getMessage()]
    assert len(lines) == 1
    assert VENUE_SYMBOL in lines[0]
    assert "3" in lines[0] and "10" in lines[0]
    assert CLIENT_ORDER_ID in lines[0]


async def test_a_pair_already_at_its_settings_logs_no_setting_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeBingxClient(leverage=Decimal("10"))

    with caplog.at_level(logging.INFO):
        await _adapter(client).build_open_order(_open(leverage=10))

    assert not [r for r in caplog.records if "leverage set" in r.getMessage()]


# --- the stop level -----------------------------------------------------------------------


async def test_a_long_opening_is_built_with_its_stop_below_the_mark() -> None:
    order = await _adapter(FakeBingxClient()).build_open_order(_open(stop_loss_pct="10"))

    assert isinstance(order, FuturesMarketOrder)
    assert order.stop_price == Decimal("45.000")


async def test_a_short_opening_is_built_with_its_stop_above_the_mark() -> None:
    order = await _adapter(FakeBingxClient()).build_open_order(
        _open(side=OrderSide.SELL, stop_loss_pct="10")
    )

    assert isinstance(order, FuturesMarketOrder)
    assert order.stop_price == Decimal("55.000")


async def test_the_stop_is_rounded_to_the_price_step_away_from_the_entry() -> None:
    client = FakeBingxClient(mark_price=Decimal("33.3333"))

    long = await _adapter(client).build_open_order(_open(stop_loss_pct="10"))
    short = await _adapter(client).build_open_order(_open(side=OrderSide.SELL, stop_loss_pct="10"))

    assert isinstance(long, FuturesMarketOrder) and isinstance(short, FuturesMarketOrder)
    # 29.99997 floors to 29.999 and 36.66663 ceils to 36.667: never tighter than asked.
    assert long.stop_price == Decimal("29.999")
    assert short.stop_price == Decimal("36.667")


async def test_a_stop_that_rounds_to_nothing_is_refused_before_any_setting() -> None:
    client = FakeBingxClient(leverage=Decimal("3"))

    with pytest.raises(OrderNotPlaceable):
        await _adapter(client).build_open_order(_open(stop_loss_pct="100"))

    assert not any(call.startswith("set_") for call in client.calls)


# --- closes ---------------------------------------------------------------------------------


async def test_a_close_is_reduce_only_in_the_venue_spelling_and_carries_no_leverage_or_stop() -> (
    None
):
    order = await _adapter(FakeBingxClient()).build_close_order(_close_spec())

    assert isinstance(order, FuturesMarketOrder)
    assert order.reduce_only is True
    assert order.leverage is None
    assert order.stop_price is None
    assert order.symbol == VENUE_SYMBOL
    assert order.client_order_id == CLIENT_ORDER_ID
    assert order.base_size == Decimal("20")
    assert order.side is OrderSide.SELL


async def test_a_short_can_be_closed_by_buying_back() -> None:
    order = await _adapter(FakeBingxClient()).build_close_order(_close_spec(side=OrderSide.BUY))

    assert isinstance(order, FuturesMarketOrder)
    assert order.side is OrderSide.BUY
    assert order.reduce_only is True


async def test_a_close_is_floored_to_the_contracts_step() -> None:
    order = await _adapter(FakeBingxClient()).build_close_order(_close_spec(base_size="20.019"))

    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("20.01")


async def test_a_close_floored_to_zero_is_refused_as_not_placeable() -> None:
    with pytest.raises(OrderNotPlaceable) as caught:
        await _adapter(FakeBingxClient()).build_close_order(_close_spec(base_size="0.004"))

    assert caught.value.symbol == VENUE_SYMBOL
    assert caught.value.size == Decimal(0)
    assert caught.value.step == Decimal("0.01")


async def test_a_close_stays_possible_on_a_symbol_that_takes_no_new_positions() -> None:
    client = FakeBingxClient(contract=replace(SOL, status="25", api_state_open=False))

    order = await _adapter(client).build_close_order(_close_spec())

    assert isinstance(order, FuturesMarketOrder)
    assert order.reduce_only is True


async def test_a_close_never_reads_an_account_setting_or_a_price() -> None:
    client = FakeBingxClient(
        raises={
            "dual_side_position": BingxApiError("down"),
            "positions": BingxApiError("down"),
            "margin_type": BingxApiError("down"),
            "leverage": BingxApiError("down"),
            "mark_price": BingxApiError("down"),
        }
    )

    order = await _adapter(client).build_close_order(_close_spec())

    assert isinstance(order, FuturesMarketOrder)
    assert client.calls == ["contract"]


# --- placing --------------------------------------------------------------------------


async def test_a_spot_order_is_refused_rather_than_mis_sent() -> None:
    adapter = _adapter(FakeBingxClient())

    with pytest.raises(ExchangeError, match="not a futures order"):
        await adapter.place(
            MarketBuy(
                client_order_id=CLIENT_ORDER_ID,
                symbol=VENUE_SYMBOL,
                quote_amount=Decimal("100"),
            )
        )


async def test_an_opening_is_placed_in_the_base_coin_with_its_stop_and_the_id_as_it_is() -> None:
    client = FakeBingxClient()

    placed = await _adapter(client).place(_opening())

    sent = client.orders[0]
    assert sent["symbol"] == VENUE_SYMBOL
    assert sent["side"] == "BUY"
    assert sent["quantity"] == Decimal("20")
    assert sent["reduce_only"] is False
    # D2: the dashed UUID, unchanged.
    assert sent["client_order_id"] == CLIENT_ORDER_ID
    assert placed == PlacedOrder(exchange_order_id="BX-1", client_order_id=CLIENT_ORDER_ID)


async def test_the_stop_goes_as_text_at_the_contracts_price_step() -> None:
    """D3: formatted by the contract, never through a float, at its ``pricePrecision``."""
    client = FakeBingxClient()

    await _adapter(client).place(_opening(stop_price="45"))

    assert client.orders[0]["stop_price"] == "45.000"


async def test_a_stop_that_rounds_to_nothing_at_the_price_step_is_refused_and_nothing_is_sent() -> (
    None
):
    client = FakeBingxClient()

    with pytest.raises(ExchangeError):
        await _adapter(client).place(_opening(stop_price="0.0001"))

    assert client.orders == []


async def test_a_sell_is_sent_in_bingxs_upper_case_spelling() -> None:
    client = FakeBingxClient()

    await _adapter(client).place(_opening(side=OrderSide.SELL, stop_price="55"))

    assert client.orders[0]["side"] == "SELL"


async def test_a_close_is_sent_reduce_only_with_no_stop() -> None:
    client = FakeBingxClient()

    await _adapter(client).place(_closing())

    sent = client.orders[0]
    assert sent["reduce_only"] is True
    assert sent["stop_price"] is None
    assert sent["quantity"] == Decimal("20")
    assert sent["side"] == "SELL"


async def test_a_size_off_the_contracts_step_is_refused_and_nothing_is_sent() -> None:
    client = FakeBingxClient()

    with pytest.raises(ExchangeError, match="step"):
        await _adapter(client).place(_opening(base_size="20.005"))

    assert client.orders == []


@pytest.mark.parametrize(
    "client_order_id", ["not-a-uuid", CLIENT_ORDER_ID.upper(), CLIENT_ORDER_ID.replace("-", "")]
)
async def test_a_client_order_id_that_is_not_a_lower_case_dashed_uuid_is_refused_unsent(
    client_order_id: str,
) -> None:
    client = FakeBingxClient()
    order = FuturesMarketOrder(
        client_order_id=client_order_id,
        symbol=VENUE_SYMBOL,
        side=OrderSide.BUY,
        base_size=Decimal("20"),
    )

    with pytest.raises(ExchangeError, match="UUID"):
        await _adapter(client).place(order)

    assert client.orders == []


@pytest.mark.parametrize(
    "refusal",
    [
        BingxApiError("clientOrderID request mismatch", code="101400"),
        BingxApiError("no permission", code="100004"),
        BingxApiError("signature mismatch", code="100001"),
        BingxApiError("insufficient margin", code="101204"),
        BingxApiError("bad parameter", http_status=400),
        BingxApiError("unauthorised", http_status=401, code="100413"),
        BingxRuleRefusal("SOL-USDT does not accept openings over the API"),
    ],
)
async def test_a_refusal_the_venue_decided_is_definitive(refusal: BingxApiError) -> None:
    """BingX saw the order and said no, so PlaceOrder may release the reservation, and
    nothing is retried as ambiguous (D8)."""
    adapter = _adapter(FakeBingxClient(raises={"place_market": refusal}))

    with pytest.raises(ExchangeError) as caught:
        await adapter.place(_opening())

    assert caught.value.__cause__ is refusal
    assert not isinstance(caught.value, PositionAlreadyFlat)


async def test_the_refusal_names_its_code() -> None:
    adapter = _adapter(
        FakeBingxClient(raises={"place_market": BingxApiError("margin too low", code="101204")})
    )

    with pytest.raises(ExchangeError, match="101204"):
        await adapter.place(_opening())


@pytest.mark.parametrize("failure", _ambiguous_failures())
async def test_an_ambiguous_failure_is_never_reported_as_definitive(
    failure: BingxApiError,
) -> None:
    """A request that timed out may well have opened a leveraged position. Reporting it as
    ExchangeError would release the capital behind it and shut the only door left to
    finding it."""
    adapter = _adapter(FakeBingxClient(raises={"place_market": failure}))

    with pytest.raises(BingxApiError) as caught:
        await adapter.place(_opening())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_an_unreadable_contract_while_placing_propagates_so_the_job_retries() -> None:
    failure = BingxApiError("gateway", http_status=502)
    client = FakeBingxClient(raises={"contract": failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).place(_opening())

    assert caught.value is failure
    assert client.orders == []


async def test_no_code_is_read_as_already_flat_until_one_is_seen() -> None:
    """D8: the answer to a reduce-only close of a flat position is not verified live (BX.7)."""
    adapter = _adapter(
        FakeBingxClient(raises={"place_market": BingxApiError("no position", code="101205")})
    )

    with pytest.raises(ExchangeError) as caught:
        await adapter.place(_closing())

    assert not isinstance(caught.value, PositionAlreadyFlat)


# --- fills ----------------------------------------------------------------------------


async def test_fills_are_read_by_our_own_id_then_the_orders_and_come_back_in_base() -> None:
    client = FakeBingxClient(order=_bingx_order("ORD-1"), fills=[_bingx_fill()])

    fills = await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert client.order_lookups == [(VENUE_SYMBOL, CLIENT_ORDER_ID, None)]
    assert [(symbol, order_id) for symbol, order_id, _, _ in client.fill_reads] == [
        (VENUE_SYMBOL, "ORD-1")
    ]
    assert len(fills) == 1
    fill = fills[0]
    assert isinstance(fill, Fill)
    assert fill.quantity == Decimal("20")
    assert fill.price == Decimal("50")
    assert fill.exchange_order_id == "ORD-1"
    # D5: BingX has no fill id, so the client's stable one is booked.
    assert fill.exchange_fill_id == "ORD-1:1787762883000:20:50"
    assert fill.fee_currency == "USDT"
    assert fill.filled_at == datetime(2026, 8, 26, 16, 48, 3, tzinfo=UTC)


async def test_the_fee_is_the_clients_positive_charge_and_is_not_flipped_again() -> None:
    """The client already turned BingX's negative commission into a positive charge (D5); a
    rebate stays negative."""
    client = FakeBingxClient(
        order=_bingx_order(), fills=[_bingx_fill(fee="0.001345"), _bingx_fill(fee="-0.01")]
    )

    fills = await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert [fill.fee for fill in fills] == [Decimal("0.001345"), Decimal("-0.01")]


async def test_the_fill_window_ends_now_and_spans_at_most_seven_days() -> None:
    client = FakeBingxClient(order=_bingx_order(), fills=[])

    await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    _, _, start_ms, end_ms = client.fill_reads[0]
    assert start_ms < NOW_MS <= end_ms
    assert end_ms - start_ms <= MAX_FILL_WINDOW_MS


async def test_the_same_fill_read_twice_books_under_the_same_id() -> None:
    client = FakeBingxClient(order=_bingx_order(), fills=[_bingx_fill()])

    first = await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)
    second = await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert first[0].exchange_fill_id == second[0].exchange_fill_id


async def test_no_fills_on_an_existing_order_is_transient_not_missing() -> None:
    """An empty list means "not published yet" OR "never placed", which lead to opposite
    decisions; only the order lookup tells them apart. Nothing in the code base raises
    ``FillsNotReady``: the settle job reads an empty list as "not settled yet"."""
    client = FakeBingxClient(order=_bingx_order(status="NEW"), fills=[])

    assert await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL) == []


async def test_no_such_order_becomes_order_not_found_and_no_fills_are_asked() -> None:
    client = FakeBingxClient(order=None)

    with pytest.raises(OrderNotFound):
        await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert client.fill_reads == []


@pytest.mark.parametrize("failing", ["order", "fills"])
async def test_a_failed_lookup_is_not_evidence_of_absence(failing: str) -> None:
    """SettleExecution reads OrderNotFound as "release the capital". A lookup that merely
    failed is not that."""
    failure = BingxApiError("gateway", http_status=502)
    client = FakeBingxClient(order=_bingx_order(), raises={failing: failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert caught.value is failure
    assert not isinstance(caught.value, OrderNotFound)


# --- the stop that rode on the opening -------------------------------------------------


async def test_the_resting_stop_is_the_one_stop_market_on_the_side_opposite_the_opening() -> None:
    client = FakeBingxClient(
        order=_bingx_order(side="BUY"),
        open_orders=[
            _resting("OTHER-1", type_="LIMIT", side="SELL"),
            _resting("ENTRY-1", type_="STOP_MARKET", side="BUY"),
            _resting("STOP-9", type_="STOP_MARKET", side="SELL"),
        ],
    )

    found = await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert found == RestingStop(venue_stop_id="STOP-9")
    assert client.order_lookups == [(VENUE_SYMBOL, CLIENT_ORDER_ID, None)]
    assert client.open_order_reads == [VENUE_SYMBOL]


async def test_a_short_openings_stop_is_a_buy() -> None:
    client = FakeBingxClient(
        order=_bingx_order(side="SELL"),
        open_orders=[_resting("SELLSTOP", side="SELL"), _resting("STOP-2", side="BUY")],
    )

    found = await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert found == RestingStop(venue_stop_id="STOP-2")


async def test_no_stop_on_the_venue_is_none() -> None:
    client = FakeBingxClient(order=_bingx_order(), open_orders=[_resting(type_="LIMIT")])

    assert await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL) is None


async def test_more_than_one_stop_is_an_error_naming_the_count_never_a_guess() -> None:
    client = FakeBingxClient(
        order=_bingx_order(), open_orders=[_resting("STOP-1"), _resting("STOP-2")]
    )

    with pytest.raises(ExchangeError, match="2"):
        await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)


async def test_an_opening_the_lookup_cannot_see_is_retried_not_answered() -> None:
    """Without the opening its side is unknown, and a lookup that lags its own write is not a
    fact (CLAUDE.md): neither 'no stop' nor an ``ExchangeError`` that closes a position."""
    client = FakeBingxClient(order=None, open_orders=[_resting()])

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert not isinstance(caught.value, ExchangeError)
    assert client.open_order_reads == []


@pytest.mark.parametrize("failing", ["order", "open_orders"])
async def test_a_definitive_refusal_finding_the_stop_is_an_exchange_error(failing: str) -> None:
    client = FakeBingxClient(
        order=_bingx_order(), raises={failing: BingxApiError("no permission", code="100004")}
    )

    with pytest.raises(ExchangeError):
        await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)


@pytest.mark.parametrize("failure", _ambiguous_failures())
@pytest.mark.parametrize("failing", ["order", "open_orders"])
async def test_an_ambiguous_failure_finding_the_stop_propagates_so_the_job_retries(
    failure: BingxApiError, failing: str
) -> None:
    """Closing a protected position because the venue timed out would be the failure this
    lookup exists to prevent."""
    client = FakeBingxClient(order=_bingx_order(), raises={failing: failure})

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


# --- what became of the stop (a fired one read live in BX.7) ----------------------------


async def test_a_stop_without_a_recorded_venue_id_cannot_be_read() -> None:
    client = FakeBingxClient()

    with pytest.raises(ExchangeError, match="venue stop id"):
        await _adapter(client).read_stop(_stop(venue_stop_id=None), CLIENT_ORDER_ID)

    assert client.order_lookups == []


@pytest.mark.parametrize("status", ["NEW", "PENDING"])
async def test_a_resting_stop_rests_and_no_fills_are_asked_for(status: str) -> None:
    client = FakeBingxClient(stop_order=_bingx_order("STOP-1", side="SELL", status=status))

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert reading == StopRests()
    assert client.order_lookups == [(VENUE_SYMBOL, None, "STOP-1")]
    assert client.fill_reads == []


def _live_fired_stop(**overrides: Any) -> FakeBingxClient:
    """What BX.7 read live: the resting stop reads FILLED by its own id and holds no fill;
    its own ``triggerOrderId`` names ANOTHER order (here the opening). The fill sits under the
    order the stop created, which ``allOrders`` lists naming the stop as its trigger."""
    settings: dict[str, Any] = {
        "stop_order": _bingx_order("STOP-1", side="SELL", status="FILLED", trigger="OPEN-1"),
        "window_orders": [
            # An earlier stop of the same symbol that fired too, inside the window.
            _bingx_order("EXEC-0", side="SELL", status="FILLED", trigger="STOP-0"),
            _bingx_order("OPEN-1", side="BUY", status="FILLED"),
            _bingx_order("EXEC-1", side="SELL", status="FILLED", trigger="STOP-1"),
        ],
        "order_fills": {
            "OPEN-1": [_bingx_fill("OPEN-1", price="55.977", quantity="0.04")],
            "EXEC-1": [_bingx_fill("EXEC-1", fee="0.001118", price="55.905", quantity="0.04")],
        },
    }
    settings.update(overrides)
    return FakeBingxClient(**settings)


async def test_a_fired_stop_is_booked_from_the_order_that_names_it_as_its_trigger() -> None:
    client = _live_fired_stop()

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    # Never the order the stop's own triggerOrderId names: that would book the opening's BUY.
    assert [order_id for _, order_id, _, _ in client.fill_reads] == ["EXEC-1"]
    assert isinstance(reading, StopFired)
    assert reading.exchange_order_id == "EXEC-1"
    # The stop's own fill at 55.905, not the opening's at 55.977.
    assert [(f.exchange_order_id, f.quantity, f.price) for f in reading.fills] == [
        ("EXEC-1", Decimal("0.04"), Decimal("55.905"))
    ]


async def test_the_orders_are_read_over_the_same_window_as_the_fills() -> None:
    client = _live_fired_stop()

    await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert len(client.order_window_reads) == 1
    symbol, start_ms, end_ms = client.order_window_reads[0]
    assert symbol == VENUE_SYMBOL
    assert (start_ms, end_ms) == client.fill_reads[0][2:]
    assert end_ms == NOW_MS
    assert end_ms - start_ms == 7 * 24 * 3_600_000 - 3_600_000


async def test_a_fired_stop_whose_created_order_is_not_listed_yet_reads_its_own_fills() -> None:
    """The port says an empty list means "not published yet": the watcher books nothing and
    looks again. The stop's own ``triggerOrderId`` is still never followed."""
    client = _live_fired_stop(
        window_orders=[
            _bingx_order("EXEC-0", side="SELL", trigger="STOP-0"),
            _bingx_order("OPEN-1", side="BUY"),
        ]
    )

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert [order_id for _, order_id, _, _ in client.fill_reads] == ["STOP-1"]
    assert reading == StopFired(exchange_order_id="STOP-1", fills=[])


async def test_two_orders_naming_the_stop_are_an_error_never_a_guess() -> None:
    client = _live_fired_stop(
        window_orders=[
            _bingx_order("EXEC-1", side="SELL", trigger="STOP-1"),
            _bingx_order("EXEC-2", side="SELL", trigger="STOP-1"),
        ]
    )

    with pytest.raises(ExchangeError, match="2 orders"):
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert client.fill_reads == []


async def test_a_resting_stop_reads_no_orders_window() -> None:
    client = _live_fired_stop(
        stop_order=_bingx_order("STOP-1", side="SELL", status="NEW", trigger="OPEN-1")
    )

    assert await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID) == StopRests()
    assert client.order_window_reads == []


async def test_a_filled_stop_no_order_names_is_read_through_its_own_order() -> None:
    client = FakeBingxClient(
        stop_order=_bingx_order("STOP-1", side="SELL", status="FILLED"),
        order_fills={
            "STOP-1": [
                _bingx_fill("STOP-1", fee="0.1", price="45", quantity="12", filled_ms=1000),
                _bingx_fill("STOP-1", fee="0.05", price="44.9", quantity="8", filled_ms=2000),
            ]
        },
    )

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert [(symbol, order_id) for symbol, order_id, _, _ in client.fill_reads] == [
        (VENUE_SYMBOL, "STOP-1")
    ]
    assert isinstance(reading, StopFired)
    assert reading.exchange_order_id == "STOP-1"
    booked = [
        (f.exchange_order_id, f.exchange_fill_id, f.quantity, f.price, f.fee, f.fee_currency)
        for f in reading.fills
    ]
    assert booked == [
        ("STOP-1", "STOP-1:1000:12:45", Decimal("12"), Decimal("45"), Decimal("0.1"), "USDT"),
        ("STOP-1", "STOP-1:2000:8:44.9", Decimal("8"), Decimal("44.9"), Decimal("0.05"), "USDT"),
    ]
    assert all(isinstance(fill, Fill) for fill in reading.fills)


async def test_a_filled_stop_whose_fills_are_not_published_yet_is_still_fired() -> None:
    """The port says an empty list means "not published yet", never that the stop did not
    fire: the order itself says it did."""
    client = FakeBingxClient(
        stop_order=_bingx_order("STOP-1", side="SELL", status="FILLED"), order_fills={}
    )

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert reading == StopFired(exchange_order_id="STOP-1", fills=[])


async def test_a_stop_the_venue_no_longer_knows_is_not_resting() -> None:
    """A stop removed by a normal close vanishes (BX.5); the lookup answers 'no such order',
    which the client returns as ``None``."""
    client = FakeBingxClient(stop_order=None)

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert reading == StopNotResting()
    assert client.fill_reads == []


async def test_a_stop_the_lookup_misses_but_open_orders_still_list_rests() -> None:
    """Nothing live shows that the order lookup serves an untriggered conditional stop. If it
    answered 'no such order' for one, every resting stop would read as gone and stop being
    watched, so a miss is believed only when the stop is not in ``openOrders`` either."""
    client = FakeBingxClient(stop_order=None, open_orders=[_resting("STOP-1")])

    assert await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID) == StopRests()
    assert client.fill_reads == []


@pytest.mark.parametrize("status", ["CANCELED", "CANCELLED", "EXPIRED"])
async def test_a_stop_that_ended_without_firing_is_not_resting(status: str) -> None:
    client = FakeBingxClient(stop_order=_bingx_order("STOP-1", side="SELL", status=status))

    assert await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID) == StopNotResting()
    assert client.fill_reads == []


@pytest.mark.parametrize("status", ["PARTIALLY_FILLED", "TRIGGERED", "FAILED", "SOMETHINGNEW"])
async def test_a_status_the_adapter_cannot_answer_for_is_an_exchange_error(status: str) -> None:
    client = FakeBingxClient(stop_order=_bingx_order("STOP-1", side="SELL", status=status))

    with pytest.raises(ExchangeError, match=status):
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)


@pytest.mark.parametrize("failure", _ambiguous_failures())
@pytest.mark.parametrize("failing_read", ["order", "fills"])
async def test_an_ambiguous_failure_reading_the_stop_propagates_so_it_stays_resting(
    failure: BingxApiError, failing_read: str
) -> None:
    client = FakeBingxClient(
        stop_order=_bingx_order("STOP-1", side="SELL", status="FILLED"),
        raises={failing_read: failure},
    )

    with pytest.raises(BingxApiError) as caught:
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


@pytest.mark.parametrize("failing_read", ["order", "fills"])
async def test_a_definitive_refusal_reading_the_stop_is_an_exchange_error(
    failing_read: str,
) -> None:
    client = FakeBingxClient(
        stop_order=_bingx_order("STOP-1", side="SELL", status="FILLED"),
        raises={failing_read: BingxApiError("no permission", code="100004")},
    )

    with pytest.raises(ExchangeError):
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)
