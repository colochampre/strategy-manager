"""``OkxVenueFillReader``: one market's fills in a window, contracts back to base, the
fee as the ledger's charge, under the market spelling reconciliation compares.

Each test crosses the symbol boundary with a different spelling per side: the reader is
asked for ``STXUSDT.P`` (the ledger's), the fake client is asked for and answers in
OKX's ``STX-USDT-SWAP``, and the fills come back as ``STXUSDT``.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from strategy_manager.execution.domain.market_symbol import market_key
from strategy_manager.reconciliation.application.ports import VenueFill, VenueFillReadError
from strategy_manager.reconciliation.infrastructure.okx_venue_fill_reader import (
    OkxVenueFillReader,
)
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument
from strategy_manager.shared.infrastructure.okx.trade_client import OkxFill

POOL = ("okx", "usdt-m", "USDT")
START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2026, 12, 2, 0, 0, 0, 500000, tzinfo=UTC)
START_MS = 1796083200000
END_MS = 1796169600500

STX = OkxInstrument(
    inst_id="STX-USDT-SWAP",
    ct_val=Decimal("10"),
    lot_size=Decimal("1"),
    min_size=Decimal("1"),
    tick_size=Decimal("0.0001"),
    max_market_size=Decimal("1000000"),
    state="live",
)


def _fill(
    trade_id: str = "t1",
    *,
    side: str = "sell",
    contracts: str = "255",
    fee: str = "-0.0204",
    sub_type: str = "2",
) -> OkxFill:
    return OkxFill(
        trade_id=trade_id,
        order_id="9001",
        side=side,
        price=Decimal("0.8"),
        contracts=Decimal(contracts),
        fee=Decimal(fee),
        fee_currency="USDT",
        sub_type=sub_type,
        timestamp_ms=1796100000123,
        bill_id="b-" + trade_id,
    )


class FakeOkxClient:
    def __init__(self, fills: list[OkxFill] | None = None, raises: Exception | None = None) -> None:
        self._fills = fills or []
        self._raises = raises
        self.instrument_calls: list[str] = []
        self.history_calls: list[tuple[str, int, int, int]] = []

    async def instrument(self, inst_id: str) -> OkxInstrument:
        self.instrument_calls.append(inst_id)
        if self._raises is not None:
            raise self._raises
        return STX

    async def fills_history(
        self, inst_id: str, begin_ms: int, end_ms: int, *, max_pages: int
    ) -> list[OkxFill]:
        self.history_calls.append((inst_id, begin_ms, end_ms, max_pages))
        return self._fills


def _reader(client: FakeOkxClient, max_pages: int = 7) -> OkxVenueFillReader:
    return OkxVenueFillReader(client, max_pages=max_pages)  # type: ignore[arg-type]


async def test_asks_okx_in_its_own_spelling_for_the_window_in_milliseconds() -> None:
    client = FakeOkxClient()

    await _reader(client).fills_in_window(POOL, "STXUSDT.P", START, END)

    assert client.history_calls == [("STX-USDT-SWAP", START_MS, END_MS, 7)]
    assert client.instrument_calls == ["STX-USDT-SWAP"]


async def test_a_fill_comes_back_in_base_under_the_market_spelling() -> None:
    client = FakeOkxClient([_fill(contracts="255")])

    fills = await _reader(client).fills_in_window(POOL, "STXUSDT.P", START, END)

    assert fills == [
        VenueFill(
            exchange_fill_id="t1",
            exchange_order_id="9001",
            symbol="STXUSDT",
            side="SELL",
            quantity=Decimal("2550"),
            price=Decimal("0.8"),
            fee=Decimal("0.0204"),
            fee_currency="USDT",
            filled_at=datetime(2026, 12, 1, 4, 40, 0, 123000, tzinfo=UTC),
        )
    ]
    assert market_key(fills[0].symbol) == market_key("STXUSDT.P")


async def test_the_fee_is_the_ledgers_positive_charge_and_a_rebate_is_negative() -> None:
    client = FakeOkxClient([_fill("t1", fee="-0.5"), _fill("t2", fee="0.1")])

    fills = await _reader(client).fills_in_window(POOL, "STXUSDT", START, END)

    assert [f.fee for f in fills] == [Decimal("0.5"), Decimal("-0.1")]


async def test_side_is_normalised_to_buy_sell() -> None:
    client = FakeOkxClient([_fill("t1", side="buy"), _fill("t2", side="sell")])

    fills = await _reader(client).fills_in_window(POOL, "STXUSDT", START, END)

    assert {f.exchange_fill_id: f.side for f in fills} == {"t1": "BUY", "t2": "SELL"}


async def test_an_unrecognised_side_raises() -> None:
    client = FakeOkxClient([_fill(side="")])

    with pytest.raises(VenueFillReadError, match="side"):
        await _reader(client).fills_in_window(POOL, "STXUSDT", START, END)


async def test_a_non_positive_quantity_raises() -> None:
    client = FakeOkxClient([_fill(contracts="0")])

    with pytest.raises(VenueFillReadError, match="quantity"):
        await _reader(client).fills_in_window(POOL, "STXUSDT", START, END)


async def test_a_venue_failure_becomes_venue_fill_read_error() -> None:
    client = FakeOkxClient(raises=OkxApiError("rate limited"))

    with pytest.raises(VenueFillReadError, match="rate limited"):
        await _reader(client).fills_in_window(POOL, "STXUSDT", START, END)


async def test_an_instrument_this_system_does_not_serve_is_a_read_error() -> None:
    client = FakeOkxClient(raises=OkxRuleRefusal("STX-USDT-SWAP is not live"))

    with pytest.raises(VenueFillReadError, match="not live"):
        await _reader(client).fills_in_window(POOL, "STXUSDT", START, END)


async def test_a_symbol_outside_the_pools_currency_is_a_read_error() -> None:
    with pytest.raises(VenueFillReadError, match="USDT"):
        await _reader(FakeOkxClient()).fills_in_window(POOL, "STXBTC", START, END)


async def test_the_reader_declares_its_own_exchange_and_venues() -> None:
    reader = _reader(FakeOkxClient())

    assert reader.exchange == "okx"
    assert reader.venues == frozenset({"usdt-m"})
