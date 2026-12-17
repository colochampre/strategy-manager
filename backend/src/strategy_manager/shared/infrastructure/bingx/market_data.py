"""BingX's mark price, current and per minute, read WITHOUT a key.

The mark, not the last trade, for the reason every other price here is: it is the price
margin and liquidation are computed from, and one print on a thin book cannot move it.

* ``GET /openApi/swap/v2/quote/premiumIndex?symbol=`` answers the current ``markPrice``,
  as one object or a list of one (read live in BX.5). The trade client sizes an opening with
  this parser and the public price source prices a simulated fill with it, so both refuse
  the same answers.
* ``GET /openApi/swap/v1/market/markPriceKlines?symbol=&interval=1m&startTime=&endTime=``
  answers ``[{"open", "close", "high", "low", "volume", "openTime", "closeTime"}]``, the
  prices as text. That shape is ccxt's example and is not verified live (BX.7).

A reconciled close is booked at the close of one asked minute, so the candle parser accepts
exactly that: the candle whose ``openTime`` is the asked minute, with a positive price.
Another minute, a missing time, a zero or a NaN would put a wrong number into an
append-only ledger, so each is refused rather than coerced.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError

PREMIUM_INDEX_PATH: Final = "/openApi/swap/v2/quote/premiumIndex"
MARK_PRICE_KLINES_PATH: Final = "/openApi/swap/v1/market/markPriceKlines"
ONE_MINUTE: Final = "1m"


def parse_mark_price(data: Any, symbol: str) -> Decimal:
    """``markPrice`` from a ``premiumIndex`` answer for ``symbol``. A row that names another
    symbol is refused, as Bybit's and OKX's public readers refuse one: another market's mark
    would size an order, or price a simulated fill, at another market's price."""
    row = data[0] if isinstance(data, list) and data else data
    if not isinstance(row, dict):
        raise BingxApiError(f"GET {PREMIUM_INDEX_PATH} returned no row for {symbol}")
    named = row.get("symbol")
    if named is not None and named != symbol:
        raise BingxApiError(f"GET {PREMIUM_INDEX_PATH} for {symbol} returned the mark of {named}")
    return _positive_price(row, "markPrice", PREMIUM_INDEX_PATH)


def parse_candle_close(data: Any, symbol: str, open_time_ms: int) -> Decimal:
    """The close of the 1-minute mark-price candle of ``symbol`` opening at
    ``open_time_ms`` (epoch milliseconds)."""
    if not isinstance(data, list):
        raise BingxApiError(f"GET {MARK_PRICE_KLINES_PATH} for {symbol} returned no list")
    for candle in data:
        if not isinstance(candle, dict):
            raise BingxApiError(
                f"GET {MARK_PRICE_KLINES_PATH} for {symbol} returned a malformed candle"
            )
        if _open_time(candle, symbol) == open_time_ms:
            return _positive_price(candle, "close", MARK_PRICE_KLINES_PATH)
    raise BingxApiError(
        f"GET {MARK_PRICE_KLINES_PATH} for {symbol} returned no candle at {open_time_ms}"
    )


def _open_time(candle: Mapping[str, Any], symbol: str) -> int:
    """``openTime`` as whole milliseconds, sent as a number or as its digits."""
    value = candle.get("openTime")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise BingxApiError(
        f"GET {MARK_PRICE_KLINES_PATH} for {symbol} returned a candle with no readable openTime"
    )


def _positive_price(row: Mapping[str, Any], field: str, path: str) -> Decimal:
    """A price BingX sends as text, or as a JSON number re-read through the digits it wrote,
    never a binary value; never a bool, and never zero, negative or not finite."""
    value = row.get(field)
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise InvalidOperation
        text = str(value).strip()
        if not text:
            raise InvalidOperation
        price = Decimal(text)
    except InvalidOperation:
        raise BingxApiError(f"GET {path} returned an unreadable {field}") from None
    if not price.is_finite() or price <= 0:
        raise BingxApiError(f"GET {path} returned a {field} that is not a positive price")
    return price
