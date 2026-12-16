"""BingX contract rules: the catalogue row, the quantity step, the minimums, which symbols
accept an opening, and the stop price's text.

Rows follow the live ``quote/contracts`` answer (probe BX.1); values are made up where a
figure is not the point.
"""

from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal
from strategy_manager.shared.infrastructure.bingx.instrument import BingxContract


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": "SOL-USDT",
        "asset": "SOL",
        "currency": "USDT",
        "size": "1",
        "quantityPrecision": 2,
        "pricePrecision": 3,
        "tradeMinQuantity": 0.04,
        "tradeMinUSDT": 2,
        "status": 1,
        "apiStateOpen": "true",
        "apiStateClose": "true",
    }
    row.update(overrides)
    return row


def _sol() -> BingxContract:
    return BingxContract.from_wire(_row())


def test_a_catalogue_row_is_read_into_decimals_and_flags() -> None:
    contract = _sol()

    assert contract.symbol == "SOL-USDT"
    assert contract.currency == "USDT"
    assert contract.status == "1"
    assert contract.api_state_open is True
    assert contract.quantity_precision == 2
    assert contract.price_precision == 3
    assert contract.min_quantity == Decimal("0.04")
    assert contract.min_notional == Decimal("2")


def test_a_figure_sent_as_text_is_read_from_its_own_digits_never_through_a_float() -> None:
    contract = BingxContract.from_wire(_row(tradeMinQuantity="0.0001", tradeMinUSDT="2.0000"))

    assert contract.min_quantity == Decimal("0.0001")
    assert contract.min_notional == Decimal("2.0000")


def test_the_size_field_is_never_read_as_the_step() -> None:
    # ``size`` is 1 for SOL and 0.0001 for BTC; the step is 10^-quantityPrecision (D1).
    contract = BingxContract.from_wire(_row(size="0.0001", quantityPrecision=2))

    assert contract.floor_quantity(Decimal("0.0599")) == Decimal("0.05")


@pytest.mark.parametrize("flag", ["false", False, "False"])
def test_an_api_closed_symbol_reads_as_not_open(flag: object) -> None:
    assert BingxContract.from_wire(_row(apiStateOpen=flag)).api_state_open is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quantityPrecision", None),
        ("quantityPrecision", "two"),
        ("pricePrecision", -1),
        ("tradeMinQuantity", ""),
        ("tradeMinQuantity", "NaN"),
        ("tradeMinUSDT", None),
        ("apiStateOpen", "maybe"),
        ("apiStateOpen", None),
        ("status", None),
        ("symbol", ""),
        ("currency", None),
    ],
)
def test_an_unreadable_row_is_an_error_never_a_default(field: str, value: Any) -> None:
    with pytest.raises(BingxApiError, match=field):
        BingxContract.from_wire(_row(**{field: value}))


@pytest.mark.parametrize(
    ("precision", "raw", "floored"),
    [
        (2, "0.0599", "0.05"),
        (2, "0.05", "0.05"),
        (0, "11.9", "11"),
        (4, "0.00019999", "0.0001"),
        (2, "0.001", "0.00"),
    ],
)
def test_a_quantity_is_floored_never_rounded_up(precision: int, raw: str, floored: str) -> None:
    contract = BingxContract.from_wire(_row(quantityPrecision=precision))

    result = contract.floor_quantity(Decimal(raw))

    assert result == Decimal(floored)
    assert format(result, "f") == floored


def test_a_live_usdt_symbol_that_accepts_the_api_may_open() -> None:
    _sol().assert_can_open()


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"status": 25}, "status 25"),
        ({"status": 0}, "status 0"),
        ({"apiStateOpen": "false"}, "over the API"),
        ({"currency": "USDC"}, "USDC"),
    ],
)
def test_a_symbol_that_cannot_open_is_refused_with_the_reason(
    overrides: dict[str, Any], reason: str
) -> None:
    contract = BingxContract.from_wire(_row(**overrides))

    with pytest.raises(BingxRuleRefusal, match=reason):
        contract.assert_can_open()


def test_a_close_is_not_blocked_by_the_flags_that_block_an_opening() -> None:
    # The same symbol that refuses an opening must still be readable and its size floorable.
    contract = BingxContract.from_wire(_row(status=25, apiStateOpen="false"))

    assert contract.floor_quantity(Decimal("0.059")) == Decimal("0.05")


def test_the_minimums_accept_a_size_that_meets_both() -> None:
    _sol().assert_tradable(Decimal("0.04"), Decimal("50"))  # 0.04 * 50 = 2 USDT, exactly


def test_a_quantity_below_the_minimum_is_refused() -> None:
    with pytest.raises(BingxRuleRefusal, match="at least 0.04"):
        _sol().assert_tradable(Decimal("0.03"), Decimal("500"))


def test_a_notional_below_the_minimum_is_refused() -> None:
    with pytest.raises(BingxRuleRefusal, match="notional"):
        _sol().assert_tradable(Decimal("0.04"), Decimal("49.99"))


def test_a_zero_quantity_is_refused() -> None:
    contract = BingxContract.from_wire(_row(tradeMinQuantity="0", tradeMinUSDT="0"))

    with pytest.raises(BingxRuleRefusal):
        contract.assert_tradable(Decimal(0), Decimal("50"))


@pytest.mark.parametrize(
    ("precision", "price", "text"),
    [
        (3, "53.8051", "53.805"),
        (3, "53.8055", "53.806"),
        (3, "5", "5.000"),
        (0, "180.5", "181"),
        (2, "12345678901234567.894", "12345678901234567.89"),
        (8, "0.00000012", "0.00000012"),
    ],
)
def test_a_stop_price_is_text_at_the_price_precision_without_a_float(
    precision: int, price: str, text: str
) -> None:
    contract = BingxContract.from_wire(_row(pricePrecision=precision))

    assert contract.format_price(Decimal(price)) == text


def test_a_non_positive_stop_price_is_refused() -> None:
    with pytest.raises(BingxRuleRefusal, match="positive"):
        _sol().format_price(Decimal("0.0001"))
