"""``OkxVenuePositionReader``: OKX's account-wide position list, contracts back to
base, in the market spelling reconciliation compares under.

The fake client answers in OKX's spelling (``STX-USDT-SWAP``); the assertions read
the reconciliation spelling (``STXUSDT``, what ``market_key`` yields for the ledger's
``STXUSDT.P``), so a test that forgot the boundary would fail.
"""

from decimal import Decimal

import pytest

from strategy_manager.execution.domain.market_symbol import market_key
from strategy_manager.reconciliation.application.ports import VenuePositionReadError
from strategy_manager.reconciliation.domain.positions import VenuePosition
from strategy_manager.reconciliation.infrastructure.okx_venue_position_reader import (
    OkxVenuePositionReader,
)
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument
from strategy_manager.shared.infrastructure.okx.trade_client import (
    OkxHeldPosition,
    OkxPosition,
)

POOL = ("okx", "usdt-m", "USDT")


def _instrument(inst_id: str, ct_val: str) -> OkxInstrument:
    return OkxInstrument(
        inst_id=inst_id,
        ct_val=Decimal(ct_val),
        lot_size=Decimal("1"),
        min_size=Decimal("1"),
        tick_size=Decimal("0.0001"),
        max_market_size=Decimal("1000000"),
        state="live",
    )


def _held(
    inst_id: str, contracts: str, mode: str = "isolated", side: str = "net"
) -> OkxHeldPosition:
    return OkxHeldPosition(
        inst_id, OkxPosition(Decimal(contracts), margin_mode=mode, position_side=side)
    )


class FakeOkxClient:
    def __init__(
        self,
        held: list[OkxHeldPosition] | None = None,
        instruments: dict[str, OkxInstrument] | None = None,
        raises: Exception | None = None,
    ) -> None:
        self._held = held or []
        self._instruments = instruments or {
            "STX-USDT-SWAP": _instrument("STX-USDT-SWAP", "10"),
            "BTC-USDT-SWAP": _instrument("BTC-USDT-SWAP", "0.01"),
        }
        self._raises = raises
        self.instrument_calls: list[str] = []
        self.position_calls = 0

    async def positions(self) -> list[OkxHeldPosition]:
        self.position_calls += 1
        if self._raises is not None:
            raise self._raises
        return self._held

    async def instrument(self, inst_id: str) -> OkxInstrument:
        self.instrument_calls.append(inst_id)
        if self._raises is not None:
            raise self._raises
        return self._instruments[inst_id]


def _reader(client: FakeOkxClient) -> OkxVenuePositionReader:
    return OkxVenuePositionReader(client)  # type: ignore[arg-type]


async def test_a_long_position_is_its_contracts_back_in_base_under_the_market_spelling() -> None:
    reader = _reader(FakeOkxClient([_held("STX-USDT-SWAP", "255")]))

    positions = await reader.open_positions(POOL)

    assert positions == [VenuePosition("STXUSDT", Decimal("2550"))]
    # The ledger holds the alert's spelling; both sides meet under market_key.
    assert market_key(positions[0].symbol) == market_key("STXUSDT.P")


async def test_a_short_position_is_negative() -> None:
    reader = _reader(FakeOkxClient([_held("BTC-USDT-SWAP", "-3")]))

    positions = await reader.open_positions(POOL)

    assert positions == [VenuePosition("BTCUSDT", Decimal("-0.03"))]


async def test_reads_every_symbol_in_one_call_and_each_instrument_once() -> None:
    client = FakeOkxClient([_held("STX-USDT-SWAP", "1"), _held("BTC-USDT-SWAP", "1")])

    positions = await _reader(client).open_positions(POOL)

    assert {p.symbol for p in positions} == {"STXUSDT", "BTCUSDT"}
    assert client.position_calls == 1
    assert sorted(client.instrument_calls) == ["BTC-USDT-SWAP", "STX-USDT-SWAP"]


async def test_a_cross_margin_position_is_still_reported() -> None:
    """Reconciliation must see a position this system never opened."""
    reader = _reader(FakeOkxClient([_held("STX-USDT-SWAP", "5", mode="cross")]))

    assert await reader.open_positions(POOL) == [VenuePosition("STXUSDT", Decimal("50"))]


async def test_a_hedged_account_nets_its_legs_per_market() -> None:
    """Hedge mode lists ``pos`` positive on both sides; the side gives the sign."""
    reader = _reader(
        FakeOkxClient(
            [
                _held("STX-USDT-SWAP", "5", side="long"),
                _held("STX-USDT-SWAP", "2", side="short"),
            ]
        )
    )

    assert await reader.open_positions(POOL) == [VenuePosition("STXUSDT", Decimal("30"))]


async def test_an_instrument_of_another_settlement_currency_is_left_to_its_own_pool() -> None:
    client = FakeOkxClient([_held("BTC-USD-SWAP", "4"), _held("STX-USDT-SWAP", "1")])

    positions = await _reader(client).open_positions(POOL)

    assert positions == [VenuePosition("STXUSDT", Decimal("10"))]
    assert client.instrument_calls == ["STX-USDT-SWAP"]


async def test_a_client_failure_is_translated_to_venue_position_read_error() -> None:
    reader = _reader(FakeOkxClient(raises=OkxApiError("rate limited")))

    with pytest.raises(VenuePositionReadError, match="rate limited"):
        await reader.open_positions(POOL)


async def test_an_instrument_this_system_does_not_serve_is_a_read_error_never_a_guess() -> None:
    """Without the contract value the position cannot be put in base: fail loud."""

    class Refusing(FakeOkxClient):
        async def instrument(self, inst_id: str) -> OkxInstrument:
            raise OkxRuleRefusal(f"{inst_id} is not live")

    reader = _reader(Refusing([_held("STX-USDT-SWAP", "1")]))

    with pytest.raises(VenuePositionReadError, match="not live"):
        await reader.open_positions(POOL)


async def test_the_reader_declares_its_own_exchange_and_venues() -> None:
    reader = _reader(FakeOkxClient())

    assert reader.exchange == "okx"
    assert reader.venues == frozenset({"usdt-m"})
