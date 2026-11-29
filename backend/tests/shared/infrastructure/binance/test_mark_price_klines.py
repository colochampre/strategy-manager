"""``parse_candle_close``: the close of one 1-minute mark-price candle in Binance's
``/fapi/v1/markPriceKlines`` answer (manual-trading MT.5a). Pure: no network (rule 1).

The answer is a list of arrays, ``[openTime, open, high, low, close, ...]``, every price a
string. Anything but exactly the asked minute's candle with a positive string close is refused:
the number prices a ledger row.
"""

from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.binance.errors import BinanceApiError
from strategy_manager.shared.infrastructure.binance.mark_price_klines import (
    MARK_PRICE_KLINES_PATH,
    parse_candle_close,
)

MINUTE_MS = 1_764_000_000_000
SYMBOL = "STXUSDT"


def _candle(open_time: int = MINUTE_MS, close: Any = "0.4633") -> list[Any]:
    closed = open_time + 59_999
    return [open_time, "0.4600", "0.4700", "0.4590", close, "0", closed, "0", 60, "0", "0", "0"]


def test_the_path_is_the_mark_price_klines_one() -> None:
    assert MARK_PRICE_KLINES_PATH == "/fapi/v1/markPriceKlines"


def test_the_close_of_the_asked_minute_is_read_exactly() -> None:
    assert parse_candle_close([_candle(close="0.46330000")], SYMBOL, MINUTE_MS) == Decimal(
        "0.46330000"
    )


def test_a_candle_of_another_minute_is_refused() -> None:
    with pytest.raises(BinanceApiError, match="candle"):
        parse_candle_close([_candle(open_time=MINUTE_MS + 60_000)], SYMBOL, MINUTE_MS)


@pytest.mark.parametrize(
    "payload",
    [[], {"code": 0}, None, "x", [[]], [["nope"]], [_candle(close=0.46)], [_candle(close="")]],
)
def test_an_answer_that_is_not_one_candle_with_a_string_close_is_refused(payload: Any) -> None:
    with pytest.raises(BinanceApiError):
        parse_candle_close(payload, SYMBOL, MINUTE_MS)


@pytest.mark.parametrize("close", ["0", "-1", "NaN", "Infinity", "abc"])
def test_a_close_that_is_not_a_positive_price_is_refused(close: str) -> None:
    with pytest.raises(BinanceApiError, match="close"):
        parse_candle_close([_candle(close=close)], SYMBOL, MINUTE_MS)
