"""The 1-minute mark-price candle of a linear symbol, read WITHOUT a key
(manual-trading MT.5a).

``GET /v5/market/mark-price-kline`` (category ``linear``) answers, in ``result``,
``{"symbol", "category", "list": [[startTime, open, high, low, close], ...]}``, every value a
string. The reconciled close of a position the venue closed outside the system prices at the
close of the minute the flat venue was first seen
(``reconciliation.application.reconciled_close``), so this parser accepts exactly ONE thing: a
candle of the asked symbol that starts at the asked minute, with a positive string close.
Another minute, another symbol, a JSON number, a zero or a NaN would put a wrong number into
an append-only ledger, so each is refused rather than coerced.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from strategy_manager.shared.infrastructure.bybit.errors import BybitApiError

MARK_PRICE_KLINE_PATH = "/v5/market/mark-price-kline"

_START_TIME = 0
_CLOSE = 4


def parse_candle_close(result: Any, symbol: str, open_time_ms: int) -> Decimal:
    """The close of the 1-minute candle of ``symbol`` that starts at ``open_time_ms``
    (epoch milliseconds), or ``BybitApiError``."""
    if not isinstance(result, dict):
        raise BybitApiError(
            f"GET {MARK_PRICE_KLINE_PATH} returned no result object, got {type(result).__name__}"
        )
    answered = result.get("symbol")
    if not isinstance(answered, str) or answered.upper() != symbol.upper():
        raise BybitApiError(
            f"GET {MARK_PRICE_KLINE_PATH} asked for {symbol} answered for {answered!r}"
        )
    candles = result.get("list")
    if not isinstance(candles, list):
        raise BybitApiError(f"GET {MARK_PRICE_KLINE_PATH} for {symbol} returned no 'list'")
    for candle in candles:
        if not isinstance(candle, list) or len(candle) <= _CLOSE:
            raise BybitApiError(
                f"GET {MARK_PRICE_KLINE_PATH} for {symbol} returned a malformed candle"
            )
        if candle[_START_TIME] != str(open_time_ms):
            continue
        close = candle[_CLOSE]
        if not isinstance(close, str) or not close:
            raise BybitApiError(f"candle close for {symbol} must be a string price, got {close!r}")
        try:
            price = Decimal(close)
        except InvalidOperation as exc:
            raise BybitApiError(f"candle close for {symbol} is not a decimal: {close!r}") from exc
        if not price.is_finite() or price <= 0:
            raise BybitApiError(
                f"candle close for {symbol} must be a positive price, got {close!r}"
            )
        return price
    raise BybitApiError(
        f"GET {MARK_PRICE_KLINE_PATH} for {symbol} returned no candle at {open_time_ms}"
    )
