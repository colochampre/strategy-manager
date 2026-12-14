"""OKX's mark price, current and per minute, read WITHOUT a key.

The mark, not the last trade, for the reason every other price here is: it is the
price margin and liquidation are computed from, and one print on a thin book
cannot move it.

* ``GET /api/v5/public/mark-price?instType=SWAP&instId=`` answers
  ``[{"instId", "markPx", "ts", ...}]``: the current mark.
* ``GET /api/v5/market/mark-price-candles?instId=&bar=1m&after=&before=&limit=``
  answers ``[[ts, o, h, l, c, confirm], ...]``, NEWEST FIRST, every value a string.
  **``after`` and ``before`` are inverted relative to intuition**: ``after=T``
  returns records OLDER than ``T`` (it pages backwards), ``before=T`` newer ones.

Neither shape was checked against the live venue. A reconciled close prices at the
close of one asked minute, so the parsers accept exactly that: the asked
instrument and, for a candle, the one starting at the asked minute, with a
positive string price. Another instrument or minute, a JSON number, a zero or a
NaN would put a wrong number into an append-only ledger, so each is refused
rather than coerced.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, Final

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError

MARK_PRICE_PATH: Final = "/api/v5/public/mark-price"
MARK_PRICE_CANDLES_PATH: Final = "/api/v5/market/mark-price-candles"
MINUTE_MS: Final = 60_000

_START_TIME: Final = 0
_CLOSE: Final = 4


def parse_mark_price(data: list[Any], inst_id: str) -> Decimal:
    """``markPx`` of ``inst_id`` from a ``public/mark-price`` answer."""
    for row in data:
        if isinstance(row, dict) and row.get("instId") == inst_id:
            return _price(row.get("markPx"), f"mark price of {inst_id}")
    raise OkxApiError(f"GET {MARK_PRICE_PATH} returned no mark price for {inst_id}")


def parse_candle_close(data: list[Any], inst_id: str, open_time_ms: int) -> Decimal:
    """The close of the 1-minute candle of ``inst_id`` starting at ``open_time_ms``
    (epoch milliseconds)."""
    for candle in data:
        if not isinstance(candle, list) or len(candle) <= _CLOSE:
            raise OkxApiError(
                f"GET {MARK_PRICE_CANDLES_PATH} for {inst_id} returned a malformed candle"
            )
        if candle[_START_TIME] != str(open_time_ms):
            continue
        return _price(candle[_CLOSE], f"candle close of {inst_id}")
    raise OkxApiError(
        f"GET {MARK_PRICE_CANDLES_PATH} for {inst_id} returned no candle at {open_time_ms}"
    )


def _price(value: Any, what: str) -> Decimal:
    if not isinstance(value, str) or not value:
        raise OkxApiError(f"{what} must be a string price, got {value!r}")
    try:
        price = Decimal(value)
    except InvalidOperation:
        raise OkxApiError(f"{what} is not a decimal: {value!r}") from None
    if not price.is_finite() or price <= 0:
        raise OkxApiError(f"{what} must be a positive price, got {value!r}")
    return price
