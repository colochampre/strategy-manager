"""OKX public mark price and mark-price candle, parsed strictly.

The wire shapes follow OKX's reference and are NOT verified live: ``public/mark-price``
answers ``[{"instId", "markPx", "ts", ...}]`` and ``market/mark-price-candles`` answers
``[[ts, o, h, l, c, confirm], ...]`` newest first, every value a string.
"""

from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.mark_price import (
    parse_candle_close,
    parse_mark_price,
)

INST = "STX-USDT-SWAP"
MINUTE = 1_795_919_640_000


def _mark(inst_id: str = INST, mark: Any = "0.4633") -> dict[str, Any]:
    return {"instType": "SWAP", "instId": inst_id, "markPx": mark, "ts": "1795919650000"}


def _candle(start: int = MINUTE, close: Any = "0.4633") -> list[Any]:
    return [str(start), "0.46", "0.47", "0.459", close, "1"]


def test_the_mark_of_the_asked_instrument_is_read() -> None:
    assert parse_mark_price([_mark("BTC-USDT-SWAP", "99000"), _mark()], INST) == Decimal("0.4633")


@pytest.mark.parametrize(
    "data",
    [
        [],
        [_mark("BTC-USDT-SWAP")],
        [_mark(mark=0.4633)],
        [_mark(mark="")],
        [_mark(mark="0")],
        [_mark(mark="-1")],
        [_mark(mark="NaN")],
        [_mark(mark="abc")],
        ["not a row"],
    ],
)
def test_a_mark_that_is_not_a_positive_string_price_of_the_asked_instrument_is_refused(
    data: list[Any],
) -> None:
    with pytest.raises(OkxApiError):
        parse_mark_price(data, INST)


def test_the_close_of_the_candle_that_starts_at_the_asked_minute_is_read() -> None:
    data = [_candle(MINUTE + 60_000, "0.50"), _candle(MINUTE, "0.4633")]

    assert parse_candle_close(data, INST, MINUTE) == Decimal("0.4633")


@pytest.mark.parametrize(
    "data",
    [
        [],
        [_candle(MINUTE - 60_000)],
        [_candle(close=0.4633)],
        [_candle(close="")],
        [_candle(close="0")],
        [_candle(close="NaN")],
        [_candle(close="abc")],
        [["only", "two"]],
        ["not a row"],
    ],
)
def test_a_candle_other_than_the_asked_minute_with_a_positive_string_close_is_refused(
    data: list[Any],
) -> None:
    with pytest.raises(OkxApiError):
        parse_candle_close(data, INST, MINUTE)
