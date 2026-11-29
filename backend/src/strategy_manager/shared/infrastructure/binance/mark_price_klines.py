"""The 1-minute mark-price candle of a USDⓈ-M symbol, read WITHOUT a key
(manual-trading MT.5a).

``GET /fapi/v1/markPriceKlines`` answers a list of arrays,
``[openTime, open, high, low, close, ...]``, every price a string. The reconciled close of
a position the venue closed outside the system prices at the close of the minute the flat
venue was first seen (``reconciliation.application.reconciled_close``), so this parser accepts
exactly ONE thing: a candle that opens at the asked minute, with a positive string close. A
candle of another minute, a JSON number, a zero or a NaN would put a wrong number into an
append-only ledger, so each is refused rather than coerced.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from strategy_manager.shared.infrastructure.binance.errors import BinanceApiError

MARK_PRICE_KLINES_PATH = "/fapi/v1/markPriceKlines"

_OPEN_TIME = 0
_CLOSE = 4


def parse_candle_close(payload: Any, symbol: str, open_time_ms: int) -> Decimal:
    """The close of the 1-minute candle of ``symbol`` that opens at ``open_time_ms``
    (epoch milliseconds), or ``BinanceApiError``."""
    if not isinstance(payload, list):
        raise BinanceApiError(f"{MARK_PRICE_KLINES_PATH} for {symbol} returned a non-list body")
    for candle in payload:
        if not isinstance(candle, list) or len(candle) <= _CLOSE:
            raise BinanceApiError(
                f"{MARK_PRICE_KLINES_PATH} for {symbol} returned a malformed candle"
            )
        if candle[_OPEN_TIME] != open_time_ms:
            continue
        close = candle[_CLOSE]
        if not isinstance(close, str) or not close:
            raise BinanceApiError(
                f"candle close for {symbol} must be a string price, got {close!r}"
            )
        try:
            price = Decimal(close)
        except InvalidOperation as exc:
            raise BinanceApiError(f"candle close for {symbol} is not a decimal: {close!r}") from exc
        if not price.is_finite() or price <= 0:
            raise BinanceApiError(
                f"candle close for {symbol} must be a positive price, got {close!r}"
            )
        return price
    raise BinanceApiError(
        f"{MARK_PRICE_KLINES_PATH} for {symbol} returned no candle opening at {open_time_ms}"
    )
