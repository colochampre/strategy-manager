"""BingX's mark price per minute: the close of one 1-minute mark-price candle.

The candle shape follows ccxt's own example for ``markPriceKlines`` (``open``, ``close``,
``high``, ``low``, ``volume``, ``openTime``, ``closeTime``, prices as text); it is not
verified live (BX.7). A reconciled close is booked at the close of one asked minute, into an
append-only ledger, so the parser accepts exactly that minute with a positive price and
refuses anything else rather than coerce it.
"""

from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.market_data import (
    parse_candle_close,
    parse_mark_price,
)

SYMBOL = "SOL-USDT"
MINUTE = 1_797_413_400_000


def _candle(**overrides: Any) -> dict[str, Any]:
    candle: dict[str, Any] = {
        "open": "53.801",
        "close": "53.809",
        "high": "53.812",
        "low": "53.798",
        "volume": "0.00",
        "openTime": MINUTE,
        "closeTime": MINUTE,
    }
    candle.update(overrides)
    return candle


def test_the_close_of_the_asked_minute_is_the_price() -> None:
    assert parse_candle_close([_candle()], SYMBOL, MINUTE) == Decimal("53.809")


def test_the_asked_minute_is_found_among_others() -> None:
    data = [
        _candle(openTime=MINUTE - 60_000, close="50"),
        _candle(),
        _candle(openTime=MINUTE + 60_000),
    ]

    assert parse_candle_close(data, SYMBOL, MINUTE) == Decimal("53.809")


def test_an_open_time_sent_as_text_is_the_same_minute() -> None:
    assert parse_candle_close([_candle(openTime=str(MINUTE))], SYMBOL, MINUTE) == Decimal("53.809")


def test_a_candle_of_another_minute_only_is_no_price() -> None:
    # The close of the minute before would put another minute's price into the ledger.
    with pytest.raises(BingxApiError, match=str(MINUTE)):
        parse_candle_close([_candle(openTime=MINUTE - 60_000)], SYMBOL, MINUTE)


@pytest.mark.parametrize("data", [[], {"openTime": MINUTE}, None, ["not a candle"]])
def test_an_answer_with_no_readable_candle_is_an_error(data: Any) -> None:
    with pytest.raises(BingxApiError):
        parse_candle_close(data, SYMBOL, MINUTE)


@pytest.mark.parametrize("close", ["0", "-1", "NaN", "", None, True, "abc"])
def test_a_close_that_is_not_a_positive_price_is_an_error(close: Any) -> None:
    with pytest.raises(BingxApiError, match="close"):
        parse_candle_close([_candle(close=close)], SYMBOL, MINUTE)


def test_a_candle_with_no_open_time_is_an_error_never_the_asked_minute() -> None:
    candle = _candle()
    del candle["openTime"]

    with pytest.raises(BingxApiError, match="openTime"):
        parse_candle_close([candle], SYMBOL, MINUTE)


def test_a_close_is_never_read_through_a_float() -> None:
    price = parse_candle_close([_candle(close="12345678901234567.89")], SYMBOL, MINUTE)

    assert price == Decimal("12345678901234567.89")


def test_the_current_mark_is_read_from_a_single_row_or_the_first_of_a_list() -> None:
    assert parse_mark_price({"symbol": SYMBOL, "markPrice": "53.8"}, SYMBOL) == Decimal("53.8")
    assert parse_mark_price([{"symbol": SYMBOL, "markPrice": "53.9"}], SYMBOL) == Decimal("53.9")


def test_the_mark_of_another_symbol_is_refused_rather_than_sized_with() -> None:
    # Another market's mark would size the order at another market's price.
    with pytest.raises(BingxApiError, match="BTC-USDT"):
        parse_mark_price({"symbol": "BTC-USDT", "markPrice": "99000"}, SYMBOL)


@pytest.mark.parametrize("data", [{"markPrice": "0"}, {"markPrice": "-2"}, {}, [], None])
def test_a_current_mark_that_is_not_a_positive_price_is_an_error(data: Any) -> None:
    with pytest.raises(BingxApiError):
        parse_mark_price(data, SYMBOL)
