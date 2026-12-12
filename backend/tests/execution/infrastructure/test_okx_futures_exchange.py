"""The live OKX futures ``ExchangePort`` adapter.

Pinned here: the sizing (margin times leverage over the venue's mark, floored to whole
contracts and converted back to the base coin, D1), the account modes read and never
switched, the definitive-versus-ambiguous rule that decides whether a failed order releases
reserved capital, the separation of "no fills yet" from "no such order", and the stop that
rides on the opening and is found again from the opening's id alone (OKX.6, OKX.6b).

The symbol wears a different spelling on each side of the boundary: the alert says
``STXUSDT.P`` and the venue is asked for ``STX-USDT-SWAP``. The client order id is the dashed
UUID this system keeps, and the venue is sent its 32 hex digits (D2).
"""

import logging
import re
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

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
from strategy_manager.execution.infrastructure.okx_futures_exchange import (
    OkxFuturesExchangeAdapter,
)
from strategy_manager.shared.domain.leverage import Leverage
from strategy_manager.shared.domain.money import Venue
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument
from strategy_manager.shared.infrastructure.okx.trade_client import (
    OkxAccountModes,
    OkxAlgoOrder,
    OkxFill,
    OkxOrder,
    OkxPlacedOrder,
    OkxPosition,
)

CLIENT_ORDER_ID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
CLIENT_HEX = "3f2504e04f8941d39a0c0305e82c3301"
ALERT_SYMBOL = "STXUSDT.P"
VENUE_SYMBOL = "STX-USDT-SWAP"
MARK = Decimal("0.5")

# STX as the live catalogue reports it: one contract is 10 STX, whole lots, a 0.0001 tick.
STX = OkxInstrument(
    inst_id=VENUE_SYMBOL,
    ct_val=Decimal("10"),
    lot_size=Decimal("1"),
    min_size=Decimal("1"),
    tick_size=Decimal("0.0001"),
    max_market_size=Decimal("1000000"),
    state="live",
)

FLAT = OkxPosition(contracts=Decimal(0), margin_mode="", position_side="")
HELD_ISOLATED = OkxPosition(contracts=Decimal(5), margin_mode="isolated", position_side="net")
HELD_CROSS = OkxPosition(contracts=Decimal(5), margin_mode="cross", position_side="net")
HELD_HEDGED = OkxPosition(contracts=Decimal(5), margin_mode="isolated", position_side="long")


class FakeOkxClient:
    def __init__(
        self,
        *,
        instrument: OkxInstrument = STX,
        mark_price: Decimal = MARK,
        modes: OkxAccountModes | None = None,
        position: OkxPosition = FLAT,
        leverage: Decimal = Decimal("10"),
        writes_apply: bool = True,
        raises: dict[str, Exception] | None = None,
        order: OkxOrder | None = None,
        fills: list[OkxFill] | None = None,
        order_fills: dict[str, list[OkxFill]] | None = None,
        algo: OkxAlgoOrder | None = None,
    ) -> None:
        self._instrument = instrument
        self._mark_price = mark_price
        self._modes = modes or OkxAccountModes(account_level="2", position_mode="net_mode")
        self._position = position
        self._leverage = leverage
        self._writes_apply = writes_apply
        self._raises = raises or {}
        self._order = order
        self._fills = fills or []
        self._order_fills = order_fills
        self._algo = algo
        # Every call, in order: what proves that nothing is written before the size is known
        # to be placeable, and that an account setting is never switched.
        self.calls: list[str] = []
        self.orders: list[dict[str, Any]] = []
        self.order_lookups: list[tuple[str, str | None, str | None]] = []
        self.fill_reads: list[tuple[str, str]] = []
        self.algo_lookups: list[str] = []
        self.mark_reads: list[str] = []

    def _maybe_raise(self, name: str) -> None:
        self.calls.append(name)
        if name in self._raises:
            raise self._raises[name]

    async def instrument(self, inst_id: str) -> OkxInstrument:
        self._maybe_raise("instrument")
        return self._instrument

    async def mark_price(self, inst_id: str) -> Decimal:
        self.mark_reads.append(inst_id)
        self._maybe_raise("mark_price")
        return self._mark_price

    async def account_modes(self) -> OkxAccountModes:
        self._maybe_raise("account_modes")
        return self._modes

    async def position(self, inst_id: str) -> OkxPosition:
        self._maybe_raise("position")
        return self._position

    async def isolated_leverage(self, inst_id: str) -> Decimal:
        self._maybe_raise("isolated_leverage")
        return self._leverage

    async def set_isolated_leverage(self, inst_id: str, leverage: Decimal) -> None:
        self._maybe_raise(f"set_isolated_leverage {leverage}")
        if self._writes_apply:
            self._leverage = leverage

    async def place_market(
        self,
        inst_id: str,
        *,
        side: str,
        contracts: Decimal,
        client_order_id: str,
        reduce_only: bool,
        stop_trigger: Decimal | None = None,
        stop_client_order_id: str | None = None,
    ) -> OkxPlacedOrder:
        self._maybe_raise("place_market")
        self.orders.append(
            {
                "inst_id": inst_id,
                "side": side,
                "contracts": contracts,
                "client_order_id": client_order_id,
                "reduce_only": reduce_only,
                "stop_trigger": stop_trigger,
                "stop_client_order_id": stop_client_order_id,
            }
        )
        return OkxPlacedOrder(order_id="OKX-1", client_order_id=client_order_id)

    async def order(
        self, inst_id: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> OkxOrder | None:
        self.order_lookups.append((inst_id, client_order_id, order_id))
        self._maybe_raise("order")
        return self._order

    async def fills(self, inst_id: str, order_id: str) -> list[OkxFill]:
        self.fill_reads.append((inst_id, order_id))
        self._maybe_raise("fills")
        if self._order_fills is not None:
            return self._order_fills.get(order_id, [])
        return self._fills

    async def algo_order(self, algo_client_order_id: str) -> OkxAlgoOrder | None:
        self.algo_lookups.append(algo_client_order_id)
        self._maybe_raise("algo_order")
        return self._algo


def _adapter(client: FakeOkxClient) -> OkxFuturesExchangeAdapter:
    return OkxFuturesExchangeAdapter(client)  # type: ignore[arg-type]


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
    *, base_size: str = "2000", stop_price: str | None = "0.45", side: OrderSide = OrderSide.BUY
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


def _closing(base_size: str = "2000", side: OrderSide = OrderSide.SELL) -> FuturesMarketOrder:
    return FuturesMarketOrder(
        client_order_id=CLIENT_ORDER_ID,
        symbol=VENUE_SYMBOL,
        side=side,
        base_size=Decimal(base_size),
        reduce_only=True,
    )


def _close_spec(base_size: str = "2000", side: OrderSide = OrderSide.SELL) -> CloseOrderSpec:
    return CloseOrderSpec(
        client_order_id=CLIENT_ORDER_ID,
        symbol=ALERT_SYMBOL,
        side=side,
        base_size=Decimal(base_size),
    )


def _refusal(item_code: str, message: str = "refused") -> OkxApiError:
    """A per-item refusal, as ``place_market`` raises it: ``code`` ``0``, the reason on the row."""
    return OkxApiError(message, code="0", item_code=item_code)


def _okx_fill(
    trade_id: str = "T-1",
    order_id: str = "OKX-1",
    contracts: str = "200",
    fee: str = "-0.5",
    price: str = "0.5",
) -> OkxFill:
    return OkxFill(
        trade_id=trade_id,
        order_id=order_id,
        side="buy",
        price=Decimal(price),
        contracts=Decimal(contracts),
        fee=Decimal(fee),
        fee_currency="USDT",
        sub_type="1",
        timestamp_ms=1787762883000,
    )


def _okx_order(order_id: str = "OKX-1") -> OkxOrder:
    return OkxOrder(
        order_id=order_id,
        client_order_id=CLIENT_HEX,
        state="filled",
        side="buy",
        average_price=Decimal("0.5"),
        filled_contracts=Decimal("200"),
        fee=Decimal("-0.5"),
        fee_currency="USDT",
    )


# --- identity ----------------------------------------------------------------------------


def test_the_adapter_is_live_and_serves_only_usdt_m_on_okx() -> None:
    assert OkxFuturesExchangeAdapter.is_live is True
    assert OkxFuturesExchangeAdapter.exchange == "okx"
    assert OkxFuturesExchangeAdapter.venues == frozenset({Venue.USDT_M.value})


def test_the_adapter_satisfies_the_exchange_port() -> None:
    port: ExchangePort = _adapter(FakeOkxClient())
    assert port.places_stop_after_fill is False


# --- sizing ------------------------------------------------------------------------------


async def test_an_opening_is_margin_times_leverage_over_the_mark_in_whole_contracts() -> None:
    client = FakeOkxClient()

    order = await _adapter(client).build_open_order(_open())

    assert isinstance(order, FuturesMarketOrder)
    # 100 * 10 / 0.5 = 2000 STX = 200 contracts of 10 STX.
    assert order.base_size == Decimal("2000")
    assert order.leverage == Decimal("10")
    assert order.reduce_only is False
    assert order.side is OrderSide.BUY
    # The venue's spelling on the order, the dashed id the system keeps.
    assert order.symbol == VENUE_SYMBOL
    assert order.client_order_id == CLIENT_ORDER_ID


async def test_the_base_size_is_the_exact_amount_of_the_whole_contracts() -> None:
    """100 * 10 / 0.3 = 3333.33 STX = 333.33 contracts, floored to 333 and so 3330 STX: the
    order carries what the venue will fill, never the unrounded size (D1)."""
    client = FakeOkxClient(mark_price=Decimal("0.3"))

    order = await _adapter(client).build_open_order(_open())

    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("3330")


async def test_the_leverage_actually_changes_the_size() -> None:
    client = FakeOkxClient(leverage=Decimal("5"))

    order = await _adapter(client).build_open_order(_open(leverage=5))

    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("1000")


async def test_an_opening_is_sized_from_the_venues_mark_never_the_alerts_price() -> None:
    client = FakeOkxClient()

    order = await _adapter(client).build_open_order(_open())

    assert client.mark_reads == [VENUE_SYMBOL]
    assert isinstance(order, FuturesMarketOrder)
    assert order.base_size == Decimal("2000")


async def test_an_unreadable_mark_price_refuses_the_opening_rather_than_using_the_alerts() -> None:
    failure = OkxApiError("gateway", http_status=502)
    client = FakeOkxClient(raises={"mark_price": failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_an_unreadable_instrument_propagates_so_the_job_retries() -> None:
    failure = OkxApiError("timeout")
    client = FakeOkxClient(raises={"instrument": failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_grant_too_small_to_reach_one_contract_is_refused_by_name() -> None:
    # 2 * 1 / 0.5 = 4 STX = 0.4 contracts, floored to 0.
    client = FakeOkxClient(leverage=Decimal("1"))

    with pytest.raises(OrderNotPlaceable) as caught:
        await _adapter(client).build_open_order(_open(granted="2", leverage=1))

    assert caught.value.symbol == VENUE_SYMBOL
    assert caught.value.size == Decimal(0)
    assert caught.value.minimum == Decimal("10")
    assert caught.value.step == Decimal("10")
    assert client.orders == []
    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_size_below_the_instruments_minimum_is_refused_by_name() -> None:
    instrument = OkxInstrument(
        inst_id=VENUE_SYMBOL,
        ct_val=Decimal("10"),
        lot_size=Decimal("1"),
        min_size=Decimal("300"),
        tick_size=Decimal("0.0001"),
        max_market_size=Decimal("1000000"),
        state="live",
    )
    client = FakeOkxClient(instrument=instrument)

    with pytest.raises(OrderNotPlaceable, match="at least 300"):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_size_above_the_market_order_cap_is_refused_by_name() -> None:
    instrument = OkxInstrument(
        inst_id=VENUE_SYMBOL,
        ct_val=Decimal("10"),
        lot_size=Decimal("1"),
        min_size=Decimal("1"),
        tick_size=Decimal("0.0001"),
        max_market_size=Decimal("100"),
        state="live",
    )
    client = FakeOkxClient(instrument=instrument)

    with pytest.raises(OrderNotPlaceable, match="caps a market order"):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


async def test_an_instrument_the_system_does_not_serve_is_refused_as_not_placeable() -> None:
    client = FakeOkxClient(
        raises={"instrument": OkxRuleRefusal("STX-USDT-SWAP is suspended, not live")}
    )

    with pytest.raises(OrderNotPlaceable, match="not live"):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


# --- the account's modes, read and never switched ------------------------------------------


@pytest.mark.parametrize(
    ("modes", "named"),
    [
        (OkxAccountModes(account_level="1", position_mode="net_mode"), "spot"),
        (OkxAccountModes(account_level="3", position_mode="net_mode"), "multi-currency"),
        (OkxAccountModes(account_level="2", position_mode="long_short_mode"), "hedged"),
        (OkxAccountModes(account_level="", position_mode=""), "unread"),
    ],
)
async def test_an_account_in_another_mode_is_refused_and_never_switched(
    modes: OkxAccountModes, named: str
) -> None:
    client = FakeOkxClient(modes=modes)

    with pytest.raises(MarginNotIsolated):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls), named
    assert client.orders == []


async def test_an_unreadable_account_mode_is_retried_not_refused() -> None:
    failure = OkxApiError("connection reset")
    client = FakeOkxClient(raises={"account_modes": failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_an_opening_refused_for_its_size_changes_no_setting() -> None:
    client = FakeOkxClient(leverage=Decimal("3"))

    with pytest.raises(OrderNotPlaceable):
        await _adapter(client).build_open_order(_open(granted="0.1"))

    assert not any(call.startswith("set_") for call in client.calls)


# --- the subscription's leverage, set then read back -----------------------------------------


async def test_a_pair_at_the_chosen_leverage_writes_nothing() -> None:
    client = FakeOkxClient(leverage=Decimal("10"))

    await _adapter(client).build_open_order(_open(leverage=10))

    assert not any(call.startswith("set_") for call in client.calls)


async def test_another_leverage_is_set_then_read_back_then_sized_at() -> None:
    client = FakeOkxClient(leverage=Decimal("3"))

    order = await _adapter(client).build_open_order(_open(leverage=10))

    assert "set_isolated_leverage 10" in client.calls
    written = client.calls.index("set_isolated_leverage 10")
    assert "isolated_leverage" in client.calls[written + 1 :]
    assert isinstance(order, FuturesMarketOrder)
    assert order.leverage == Decimal("10")
    assert order.base_size == Decimal("2000")


async def test_a_leverage_the_venue_does_not_read_back_refuses_the_opening() -> None:
    client = FakeOkxClient(leverage=Decimal("3"), writes_apply=False)

    with pytest.raises(LeverageNotApplied, match="read back at 3"):
        await _adapter(client).build_open_order(_open(leverage=10))

    assert client.orders == []


async def test_a_leverage_the_venue_refuses_ends_the_opening_definitively() -> None:
    client = FakeOkxClient(
        leverage=Decimal("3"), raises={"set_isolated_leverage 10": _refusal("59000", "refused")}
    )

    with pytest.raises(LeverageNotApplied) as caught:
        await _adapter(client).build_open_order(_open(leverage=10))

    assert "59000" in str(caught.value)


@pytest.mark.parametrize(
    "failure",
    [
        OkxApiError("server busy", code="50013"),
        OkxApiError("connection reset"),
        OkxApiError("gateway", http_status=502),
        OkxApiError("throttled", http_status=429),
    ],
)
async def test_a_write_whose_outcome_is_unknown_is_retried_not_refused(
    failure: OkxApiError,
) -> None:
    client = FakeOkxClient(leverage=Decimal("3"), raises={"set_isolated_leverage 10": failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).build_open_order(_open(leverage=10))

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_pair_held_at_another_leverage_is_a_conflict_and_nothing_is_written() -> None:
    client = FakeOkxClient(leverage=Decimal("3"), position=HELD_ISOLATED)

    with pytest.raises(LeverageConflict):
        await _adapter(client).build_open_order(_open(leverage=10))

    assert not any(call.startswith("set_") for call in client.calls)


async def test_a_pair_held_at_the_same_leverage_opens_without_a_write() -> None:
    client = FakeOkxClient(leverage=Decimal("10"), position=HELD_ISOLATED)

    order = await _adapter(client).build_open_order(_open(leverage=10))

    assert isinstance(order, FuturesMarketOrder)
    assert not any(call.startswith("set_") for call in client.calls)


@pytest.mark.parametrize("held", [HELD_CROSS, HELD_HEDGED])
async def test_a_held_position_that_is_not_isolated_and_net_is_refused(
    held: OkxPosition,
) -> None:
    client = FakeOkxClient(position=held)

    with pytest.raises(MarginNotIsolated):
        await _adapter(client).build_open_order(_open())

    assert not any(call.startswith("set_") for call in client.calls)


async def test_an_unreadable_position_refuses_the_opening_rather_than_assuming_flat() -> None:
    failure = OkxApiError("timeout")
    client = FakeOkxClient(raises={"position": failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).build_open_order(_open())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_leverage_written_and_read_back_is_logged_with_what_changed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeOkxClient(leverage=Decimal("3"))

    with caplog.at_level(logging.INFO):
        await _adapter(client).build_open_order(_open(leverage=10))

    lines = [r.getMessage() for r in caplog.records if "leverage set" in r.getMessage()]
    assert len(lines) == 1
    assert VENUE_SYMBOL in lines[0]
    assert "3" in lines[0] and "10" in lines[0]
    assert CLIENT_ORDER_ID in lines[0]


async def test_a_pair_already_at_the_leverage_logs_no_setting_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeOkxClient(leverage=Decimal("10"))

    with caplog.at_level(logging.INFO):
        await _adapter(client).build_open_order(_open(leverage=10))

    assert not [r for r in caplog.records if "leverage set" in r.getMessage()]


# --- the stop level -----------------------------------------------------------------------------


async def test_a_long_opening_is_built_with_its_stop_below_the_mark() -> None:
    order = await _adapter(FakeOkxClient()).build_open_order(_open(stop_loss_pct="10"))

    assert isinstance(order, FuturesMarketOrder)
    assert order.stop_price == Decimal("0.4500")


async def test_a_short_opening_is_built_with_its_stop_above_the_mark() -> None:
    order = await _adapter(FakeOkxClient()).build_open_order(
        _open(side=OrderSide.SELL, stop_loss_pct="10")
    )

    assert isinstance(order, FuturesMarketOrder)
    assert order.stop_price == Decimal("0.5500")


async def test_the_stop_is_rounded_to_the_ticks_away_from_the_entry() -> None:
    client = FakeOkxClient(mark_price=Decimal("0.3333"))

    long = await _adapter(client).build_open_order(_open(stop_loss_pct="10"))
    short = await _adapter(client).build_open_order(_open(side=OrderSide.SELL, stop_loss_pct="10"))

    assert isinstance(long, FuturesMarketOrder) and isinstance(short, FuturesMarketOrder)
    # 0.29997 floors to 0.2999 and 0.36663 ceils to 0.3667: never tighter than asked.
    assert long.stop_price == Decimal("0.2999")
    assert short.stop_price == Decimal("0.3667")


async def test_a_stop_that_rounds_to_nothing_is_refused_before_any_setting() -> None:
    client = FakeOkxClient(leverage=Decimal("3"))

    with pytest.raises(OrderNotPlaceable):
        await _adapter(client).build_open_order(_open(stop_loss_pct="100"))

    assert not any(call.startswith("set_") for call in client.calls)


# --- closes ---------------------------------------------------------------------------------------


async def test_a_close_is_reduce_only_in_the_venue_spelling_and_carries_no_leverage_or_stop() -> (
    None
):
    order = await _adapter(FakeOkxClient()).build_close_order(_close_spec())

    assert isinstance(order, FuturesMarketOrder)
    assert order.reduce_only is True
    assert order.leverage is None
    assert order.stop_price is None
    assert order.symbol == VENUE_SYMBOL
    assert order.client_order_id == CLIENT_ORDER_ID
    assert order.base_size == Decimal("2000")
    assert order.side is OrderSide.SELL


async def test_a_short_can_be_closed_by_buying_back() -> None:
    order = await _adapter(FakeOkxClient()).build_close_order(_close_spec(side=OrderSide.BUY))

    assert isinstance(order, FuturesMarketOrder)
    assert order.side is OrderSide.BUY
    assert order.reduce_only is True


async def test_a_close_that_is_not_whole_contracts_is_refused_rather_than_rounded() -> None:
    """2005 STX is 200.5 contracts. D1 says a ledger-sized close is whole contracts, so this
    is a ledger that disagrees with the venue, and rounding would hide it either way."""
    with pytest.raises(OrderNotPlaceable, match="whole contracts"):
        await _adapter(FakeOkxClient()).build_close_order(_close_spec(base_size="2005"))


async def test_a_close_floored_to_zero_is_refused_as_not_placeable() -> None:
    with pytest.raises(OrderNotPlaceable) as caught:
        await _adapter(FakeOkxClient()).build_close_order(_close_spec(base_size="5"))

    assert caught.value.symbol == VENUE_SYMBOL
    assert caught.value.size == Decimal(0)


async def test_a_close_of_an_instrument_not_served_is_refused_as_not_placeable() -> None:
    client = FakeOkxClient(raises={"instrument": OkxRuleRefusal("not live")})

    with pytest.raises(OrderNotPlaceable):
        await _adapter(client).build_close_order(_close_spec())


async def test_a_close_never_reads_an_account_setting_or_a_price() -> None:
    client = FakeOkxClient(
        raises={
            "account_modes": OkxApiError("down"),
            "position": OkxApiError("down"),
            "isolated_leverage": OkxApiError("down"),
            "mark_price": OkxApiError("down"),
        }
    )

    order = await _adapter(client).build_close_order(_close_spec())

    assert isinstance(order, FuturesMarketOrder)
    assert client.calls == ["instrument"]


# --- placing --------------------------------------------------------------------------


async def test_a_spot_order_is_refused_rather_than_mis_sent() -> None:
    adapter = _adapter(FakeOkxClient())

    with pytest.raises(ExchangeError, match="not a futures order"):
        await adapter.place(
            MarketBuy(
                client_order_id=CLIENT_ORDER_ID,
                symbol=VENUE_SYMBOL,
                quote_amount=Decimal("100"),
            )
        )


async def test_an_opening_is_placed_in_contracts_with_its_stop_and_the_ids_okx_takes() -> None:
    client = FakeOkxClient()

    placed = await _adapter(client).place(_opening())

    sent = client.orders[0]
    assert sent["inst_id"] == VENUE_SYMBOL
    assert sent["side"] == "buy"
    assert sent["contracts"] == Decimal("200")
    assert sent["reduce_only"] is False
    assert sent["stop_trigger"] == Decimal("0.45")
    # D2: the UUID's 32 hex digits, never the dashed 36.
    assert sent["client_order_id"] == CLIENT_HEX
    assert placed == PlacedOrder(exchange_order_id="OKX-1", client_order_id=CLIENT_ORDER_ID)


async def test_a_sell_is_sent_in_okxs_lower_case_spelling() -> None:
    client = FakeOkxClient()

    await _adapter(client).place(_opening(side=OrderSide.SELL, stop_price="0.55"))

    assert client.orders[0]["side"] == "sell"


async def test_the_stops_own_id_is_32_hex_digits_and_never_the_openings() -> None:
    client = FakeOkxClient()

    await _adapter(client).place(_opening())

    stop_id = client.orders[0]["stop_client_order_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", stop_id)
    assert stop_id != CLIENT_HEX


async def test_the_stops_id_is_derived_from_the_openings_so_a_retry_reuses_it() -> None:
    first, second = FakeOkxClient(), FakeOkxClient()

    await _adapter(first).place(_opening())
    await _adapter(second).place(_opening())

    assert first.orders[0]["stop_client_order_id"] == second.orders[0]["stop_client_order_id"]


async def test_two_openings_never_share_a_stop_id() -> None:
    client = FakeOkxClient()
    other = FuturesMarketOrder(
        client_order_id=str(uuid4()),
        symbol=VENUE_SYMBOL,
        side=OrderSide.BUY,
        base_size=Decimal("2000"),
        stop_price=Decimal("0.45"),
    )

    await _adapter(client).place(_opening())
    await _adapter(client).place(other)

    assert client.orders[0]["stop_client_order_id"] != client.orders[1]["stop_client_order_id"]


async def test_a_close_is_sent_reduce_only_with_no_stop() -> None:
    client = FakeOkxClient()

    await _adapter(client).place(_closing())

    sent = client.orders[0]
    assert sent["reduce_only"] is True
    assert sent["stop_trigger"] is None
    assert sent["stop_client_order_id"] is None
    assert sent["contracts"] == Decimal("200")
    assert sent["side"] == "sell"


async def test_a_size_that_is_not_whole_contracts_is_refused_and_nothing_is_sent() -> None:
    client = FakeOkxClient()

    with pytest.raises(ExchangeError, match="whole contracts"):
        await _adapter(client).place(_opening(base_size="2005"))

    assert client.orders == []


async def test_a_client_order_id_that_is_not_a_uuid_is_refused_and_nothing_is_sent() -> None:
    client = FakeOkxClient()
    order = FuturesMarketOrder(
        client_order_id="not-a-uuid",
        symbol=VENUE_SYMBOL,
        side=OrderSide.BUY,
        base_size=Decimal("2000"),
    )

    with pytest.raises(ExchangeError, match="UUID"):
        await _adapter(client).place(order)

    assert client.orders == []


@pytest.mark.parametrize(
    "refusal",
    [
        _refusal("50123", "This API Key does not have trading permission"),
        _refusal("51008", "Order failed. Insufficient USDT margin"),
        OkxApiError("bad parameter", code="51000"),
        OkxApiError("unauthorised", http_status=401, code="50123"),
        OkxApiError("bad request", http_status=400),
    ],
)
async def test_a_refusal_the_venue_decided_is_definitive(refusal: OkxApiError) -> None:
    """``50123`` is the key not trading that coin (D3): OKX saw the order and said no, so
    PlaceOrder may release the reservation, and nothing is retried as ambiguous."""
    adapter = _adapter(FakeOkxClient(raises={"place_market": refusal}))

    with pytest.raises(ExchangeError) as caught:
        await adapter.place(_opening())

    assert caught.value.__cause__ is refusal
    assert not isinstance(caught.value, PositionAlreadyFlat)


async def test_the_refusal_names_its_per_item_code() -> None:
    adapter = _adapter(
        FakeOkxClient(raises={"place_market": _refusal("50123", "no permission for the Crypto")})
    )

    with pytest.raises(ExchangeError, match="50123"):
        await adapter.place(_opening())


@pytest.mark.parametrize(
    "failure",
    [
        OkxApiError("service unavailable", code="50001"),
        OkxApiError("timeout", code="50004"),
        OkxApiError("rate limited", code="50011"),
        OkxApiError("system busy", code="50013"),
        OkxApiError("system error", code="50026"),
        OkxApiError("timestamp expired", code="50102"),
        OkxApiError("bad timestamp", code="50112"),
        _refusal("51149", "order timed out"),
        _refusal("50013", "system busy"),
        OkxApiError("connection reset"),
        OkxApiError("gateway", http_status=502),
        OkxApiError("internal", http_status=500, code="1"),
        OkxApiError("timeout", http_status=408),
        OkxApiError("throttled", http_status=429),
    ],
)
async def test_an_ambiguous_failure_is_never_reported_as_definitive(
    failure: OkxApiError,
) -> None:
    """A request that timed out may well have opened a leveraged position. Reporting it as
    ExchangeError would release the capital behind it and shut the only door left to
    finding it."""
    adapter = _adapter(FakeOkxClient(raises={"place_market": failure}))

    with pytest.raises(OkxApiError) as caught:
        await adapter.place(_opening())

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_reduce_only_close_on_a_flat_position_is_already_flat() -> None:
    """51169 is OKX's "no position in this contract that can be closed". Not verified
    live (the stop firing under a close in flight has not been seen on OKX)."""
    adapter = _adapter(FakeOkxClient(raises={"place_market": _refusal("51169")}))

    with pytest.raises(PositionAlreadyFlat):
        await adapter.place(_closing())


async def test_the_flat_position_code_on_an_opening_is_an_ordinary_refusal() -> None:
    adapter = _adapter(FakeOkxClient(raises={"place_market": _refusal("51169")}))

    with pytest.raises(ExchangeError) as caught:
        await adapter.place(_opening())

    assert not isinstance(caught.value, PositionAlreadyFlat)


# --- fills ----------------------------------------------------------------------------


async def test_fills_are_read_by_our_own_id_then_the_orders_and_come_back_in_base() -> None:
    client = FakeOkxClient(order=_okx_order("OKX-1"), fills=[_okx_fill()])

    fills = await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert client.order_lookups == [(VENUE_SYMBOL, CLIENT_HEX, None)]
    assert client.fill_reads == [(VENUE_SYMBOL, "OKX-1")]
    assert len(fills) == 1
    fill = fills[0]
    assert isinstance(fill, Fill)
    # 200 contracts of 10 STX.
    assert fill.quantity == Decimal("2000")
    assert fill.price == Decimal("0.5")
    assert fill.exchange_order_id == "OKX-1"
    assert fill.exchange_fill_id == "T-1"
    assert fill.fee_currency == "USDT"
    assert fill.filled_at.year == 2026


async def test_okxs_negative_fee_is_booked_as_a_positive_charge() -> None:
    """OKX reports a charge as a negative number (OKX.6); the ledger, as on Bybit, books a
    charge as a positive one."""
    client = FakeOkxClient(
        order=_okx_order(), fills=[_okx_fill(fee="-0.28105"), _okx_fill("T-2", fee="0.01")]
    )

    fills = await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert [fill.fee for fill in fills] == [Decimal("0.28105"), Decimal("-0.01")]


async def test_no_fills_on_an_existing_order_is_transient_not_missing() -> None:
    """An empty list means "not published yet" OR "never placed", which lead to opposite
    decisions; only the order lookup tells them apart."""
    client = FakeOkxClient(order=_okx_order(), fills=[])

    assert await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL) == []


async def test_no_such_order_becomes_order_not_found_and_no_fills_are_asked() -> None:
    client = FakeOkxClient(order=None)

    with pytest.raises(OrderNotFound):
        await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert client.fill_reads == []


@pytest.mark.parametrize("failing", ["order", "fills"])
async def test_a_failed_lookup_is_not_evidence_of_absence(failing: str) -> None:
    """SettleExecution reads OrderNotFound as "release the capital". A lookup that merely
    failed is not that."""
    failure = OkxApiError("gateway", http_status=502)
    client = FakeOkxClient(order=_okx_order(), raises={failing: failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).fetch_fills(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert caught.value is failure
    assert not isinstance(caught.value, OrderNotFound)


# --- the stop that rode on the opening -----------------------------------------------


async def _placed_stop_id() -> str:
    """The id the adapter gave the stop when it placed the opening."""
    placer = FakeOkxClient()
    await _adapter(placer).place(_opening())
    return str(placer.orders[0]["stop_client_order_id"])


def _algo(
    stop_id: str, state: str, order_ids: tuple[str, ...] = (), algo_id: str = "ALGO-1"
) -> OkxAlgoOrder:
    return OkxAlgoOrder(
        inst_id=VENUE_SYMBOL,
        algo_id=algo_id,
        algo_client_order_id=stop_id,
        state=state,
        order_ids=order_ids,
        actual_size=None,
        trigger_price=Decimal("0.45"),
    )


def _stop(venue_stop_id: str | None = "ALGO-1") -> ProtectiveStop:
    return ProtectiveStop(
        id=uuid4(),
        execution_attempt_id=uuid4(),
        allocation_id=uuid4(),
        exchange="okx",
        venue="usdt-m",
        symbol=ALERT_SYMBOL,
        position_side=PositionSide.LONG,
        stop_loss_pct=Decimal("10"),
        trigger_price=Decimal("0.45"),
        status=StopStatus.RESTING,
        venue_stop_id=venue_stop_id,
        client_stop_id=None,
    )


async def test_the_resting_stop_is_found_by_the_id_derived_from_the_openings() -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, "live", algo_id="ALGO-9"))

    found = await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert found == RestingStop(venue_stop_id="ALGO-9")
    assert client.algo_lookups == [stop_id]


async def test_no_stop_on_the_venue_is_none() -> None:
    client = FakeOkxClient(algo=None)

    assert await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL) is None


@pytest.mark.parametrize("state", ["canceled", "order_failed", "pause"])
async def test_a_stop_that_does_not_rest_is_not_found(state: str) -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, state))

    assert await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL) is None


async def test_a_stop_that_already_fired_is_still_a_stop_the_opening_carried() -> None:
    """Closing a position whose stop fired in the second between the fill and this read would
    only hit a flat account; the stop watcher reads what became of it."""
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, "effective", ("ORD-S",)))

    found = await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert found == RestingStop(venue_stop_id="ALGO-1")


async def test_a_definitive_refusal_finding_the_stop_is_an_exchange_error() -> None:
    client = FakeOkxClient(raises={"algo_order": OkxApiError("no permission", code="50100")})

    with pytest.raises(ExchangeError):
        await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)


@pytest.mark.parametrize(
    "failure",
    [
        OkxApiError("server busy", code="50013"),
        OkxApiError("connection reset"),
        OkxApiError("gateway", http_status=502),
        OkxApiError("throttled", http_status=429),
    ],
)
async def test_an_ambiguous_failure_finding_the_stop_propagates_so_the_job_retries(
    failure: OkxApiError,
) -> None:
    """Closing a protected position because the venue timed out would be the failure this
    lookup exists to prevent."""
    client = FakeOkxClient(raises={"algo_order": failure})

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).find_resting_stop(CLIENT_ORDER_ID, ALERT_SYMBOL)

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


async def test_a_live_stop_rests_and_no_fills_are_asked_for() -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, "live"))

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert reading == StopRests()
    assert client.algo_lookups == [stop_id]
    assert client.fill_reads == []


async def test_a_fired_stop_is_read_through_the_fills_of_each_order_it_placed() -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(
        algo=_algo(stop_id, "effective", ("ORD-S1", "ORD-S2")),
        order_fills={
            "ORD-S1": [_okx_fill("T-1", "ORD-S1", contracts="3", fee="-0.1", price="0.45")],
            "ORD-S2": [_okx_fill("T-2", "ORD-S2", contracts="2", fee="-0.05", price="0.44")],
        },
    )

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert client.fill_reads == [(VENUE_SYMBOL, "ORD-S1"), (VENUE_SYMBOL, "ORD-S2")]
    assert isinstance(reading, StopFired)
    assert reading.exchange_order_id == "ORD-S1"
    booked = [
        (f.exchange_order_id, f.exchange_fill_id, f.quantity, f.price, f.fee, f.fee_currency)
        for f in reading.fills
    ]
    assert booked == [
        ("ORD-S1", "T-1", Decimal("30"), Decimal("0.45"), Decimal("0.1"), "USDT"),
        ("ORD-S2", "T-2", Decimal("20"), Decimal("0.44"), Decimal("0.05"), "USDT"),
    ]
    assert all(isinstance(fill, Fill) for fill in reading.fills)


async def test_a_fired_stop_whose_fills_are_not_published_yet_is_still_fired() -> None:
    """The port says an empty list means "not published yet", never that the stop did not
    fire: the algo order itself says it did."""
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, "effective", ("ORD-S1",)), order_fills={})

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert reading == StopFired(exchange_order_id="ORD-S1", fills=[])


async def test_a_fired_stop_that_names_no_order_falls_back_to_its_own_id() -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, "effective", (), algo_id="ALGO-1"))

    reading = await _adapter(client).read_stop(_stop(venue_stop_id="ALGO-1"), CLIENT_ORDER_ID)

    assert reading == StopFired(exchange_order_id="ALGO-1", fills=[])


async def test_a_stop_the_venue_no_longer_knows_is_not_resting() -> None:
    """A cancelled stop and one removed by a normal close read ``51603``, which the client
    returns as ``None`` (OKX.4, OKX.6)."""
    client = FakeOkxClient(algo=None)

    reading = await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert reading == StopNotResting()
    assert client.fill_reads == []


@pytest.mark.parametrize("state", ["canceled", "order_failed"])
async def test_a_stop_that_ended_without_firing_is_not_resting(state: str) -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, state))

    assert await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID) == StopNotResting()


@pytest.mark.parametrize("state", ["pause", "partially_effective", "somethingnew"])
async def test_a_state_the_adapter_cannot_answer_for_is_an_exchange_error(state: str) -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(algo=_algo(stop_id, state))

    with pytest.raises(ExchangeError, match=state):
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)


@pytest.mark.parametrize(
    "failure",
    [
        OkxApiError("server busy", code="50013"),
        OkxApiError("connection reset"),
        OkxApiError("gateway", http_status=502),
        OkxApiError("throttled", http_status=429),
    ],
)
@pytest.mark.parametrize("failing_read", ["algo_order", "fills"])
async def test_an_ambiguous_failure_propagates_so_the_stop_stays_resting(
    failure: OkxApiError, failing_read: str
) -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(
        algo=_algo(stop_id, "effective", ("ORD-S1",)), raises={failing_read: failure}
    )

    with pytest.raises(OkxApiError) as caught:
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)

    assert caught.value is failure
    assert not isinstance(caught.value, ExchangeError)


@pytest.mark.parametrize("failing_read", ["algo_order", "fills"])
async def test_a_definitive_refusal_reading_the_stop_is_an_exchange_error(
    failing_read: str,
) -> None:
    stop_id = await _placed_stop_id()
    client = FakeOkxClient(
        algo=_algo(stop_id, "effective", ("ORD-S1",)),
        raises={failing_read: OkxApiError("no permission", code="50100")},
    )

    with pytest.raises(ExchangeError):
        await _adapter(client).read_stop(_stop(), CLIENT_ORDER_ID)


def test_the_dashed_uuid_and_its_hex_spelling_name_the_same_order() -> None:
    """Pins the fixture itself: the two spellings the tests cross the boundary with."""
    assert UUID(CLIENT_ORDER_ID).hex == CLIENT_HEX
