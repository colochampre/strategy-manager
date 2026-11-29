"""``parse_candle_close``: the close of one 1-minute mark-price candle in Bybit's
``/v5/market/mark-price-kline`` result (manual-trading MT.5a). Pure: no network (rule 1).

The result is ``{"symbol", "category", "list": [[startTime, open, high, low, close], ...]}``,
every value a string. Anything but exactly the asked minute's candle, of the asked symbol, with a
positive string close is refused: the number prices a ledger row.
"""

from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.bybit.errors import BybitApiError
from strategy_manager.shared.infrastructure.bybit.mark_price_kline import (
    MARK_PRICE_KLINE_PATH,
    parse_candle_close,
)

MINUTE_MS = 1_764_000_000_000
SYMBOL = "STXUSDT"


def _result(
    rows: list[list[Any]] | None = None, symbol: str = SYMBOL, close: Any = "0.4633"
) -> dict[str, Any]:
    if rows is None:
        rows = [[str(MINUTE_MS), "0.4600", "0.4700", "0.4590", close]]
    return {"symbol": symbol, "category": "linear", "list": rows}


def test_the_path_is_the_mark_price_kline_one() -> None:
    assert MARK_PRICE_KLINE_PATH == "/v5/market/mark-price-kline"


def test_the_close_of_the_asked_minute_is_read_exactly() -> None:
    assert parse_candle_close(_result(close="0.46330000"), SYMBOL, MINUTE_MS) == Decimal(
        "0.46330000"
    )


def test_a_candle_of_another_minute_is_refused() -> None:
    other = [[str(MINUTE_MS + 60_000), "1", "1", "1", "1"]]
    with pytest.raises(BybitApiError, match="candle"):
        parse_candle_close(_result(other), SYMBOL, MINUTE_MS)


def test_a_result_for_another_symbol_is_refused() -> None:
    with pytest.raises(BybitApiError, match="BTCUSDT"):
        parse_candle_close(_result(symbol="BTCUSDT"), SYMBOL, MINUTE_MS)


@pytest.mark.parametrize(
    "result",
    [None, [], "x", {"symbol": SYMBOL}, _result([]), _result([["nope"]]), _result(close=0.46)],
)
def test_a_result_that_is_not_one_candle_with_a_string_close_is_refused(result: Any) -> None:
    with pytest.raises(BybitApiError):
        parse_candle_close(result, SYMBOL, MINUTE_MS)


@pytest.mark.parametrize("close", ["0", "-1", "NaN", "Infinity", "abc", ""])
def test_a_close_that_is_not_a_positive_price_is_refused(close: str) -> None:
    with pytest.raises(BybitApiError, match="close"):
        parse_candle_close(_result(close=close), SYMBOL, MINUTE_MS)
