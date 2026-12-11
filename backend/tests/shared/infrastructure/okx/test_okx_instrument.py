"""OKX instrument rules: which contracts are served, and the contract arithmetic.

Rows follow the live ``public/instruments`` answer (probe OKX.1, OKX.6); values are
made up where a figure is not the point.
"""

from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "instId": "STX-USDT-SWAP",
        "instType": "SWAP",
        "ctType": "linear",
        "settleCcy": "USDT",
        "ctValCcy": "STX",
        "ctVal": "10",
        "lotSz": "1",
        "minSz": "1",
        "tickSz": "0.0001",
        "maxMktSz": "5000",
        "state": "live",
    }
    row.update(overrides)
    return row


def _stx() -> OkxInstrument:
    return OkxInstrument.from_wire(_row())


def test_a_live_linear_usdt_perpetual_of_its_own_coin_is_served() -> None:
    instrument = _stx()

    assert instrument.inst_id == "STX-USDT-SWAP"
    assert instrument.ct_val == Decimal("10")
    assert instrument.lot_size == Decimal("1")
    assert instrument.min_size == Decimal("1")
    assert instrument.tick_size == Decimal("0.0001")
    assert instrument.max_market_size == Decimal("5000")
    assert instrument.state == "live"


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"ctType": "inverse"}, "linear"),
        ({"settleCcy": "USDC"}, "USDT"),
        ({"ctValCcy": "USD"}, "base coin"),
        ({"state": "suspend"}, "live"),
        ({"state": "preopen"}, "live"),
    ],
)
def test_an_instrument_that_cannot_be_served_is_refused_with_the_reason(
    overrides: dict[str, Any], reason: str
) -> None:
    with pytest.raises(OkxRuleRefusal, match=reason):
        OkxInstrument.from_wire(_row(**overrides))


def test_a_rule_refusal_is_an_okx_api_error() -> None:
    assert issubclass(OkxRuleRefusal, OkxApiError)


def test_a_row_with_an_unreadable_figure_is_an_error() -> None:
    with pytest.raises(OkxApiError, match="lotSz"):
        OkxInstrument.from_wire(_row(lotSz=""))


def test_contracts_for_divides_by_the_contract_value_and_floors_to_whole_lots() -> None:
    # 25.7 STX is 2.57 contracts of 10 STX, and the lot is 1: two contracts.
    assert _stx().contracts_for(Decimal("25.7")) == Decimal("2")


def test_contracts_for_floors_to_the_lot_not_to_one() -> None:
    sol = OkxInstrument.from_wire(
        _row(instId="SOL-USDT-SWAP", ctValCcy="SOL", ctVal="1", lotSz="0.01", minSz="0.01")
    )

    assert sol.contracts_for(Decimal("0.5789")) == Decimal("0.57")


def test_contracts_for_never_rounds_up() -> None:
    assert _stx().contracts_for(Decimal("9.999")) == Decimal("0")


def test_base_for_is_contracts_times_the_contract_value() -> None:
    assert _stx().base_for(Decimal("3")) == Decimal("30")


def test_a_base_size_survives_the_round_trip_when_it_is_whole_contracts() -> None:
    instrument = _stx()
    contracts = instrument.contracts_for(Decimal("30"))

    assert instrument.base_for(contracts) == Decimal("30")


def test_assert_tradable_accepts_the_bounds() -> None:
    instrument = _stx()

    instrument.assert_tradable(Decimal("1"))
    instrument.assert_tradable(Decimal("5000"))


def test_assert_tradable_refuses_below_the_minimum_size() -> None:
    with pytest.raises(OkxRuleRefusal, match="at least 1 contracts"):
        _stx().assert_tradable(Decimal("0"))


def test_assert_tradable_refuses_above_the_market_cap() -> None:
    with pytest.raises(OkxRuleRefusal, match="caps a market order at 5000"):
        _stx().assert_tradable(Decimal("5001"))
