"""Order placement, settings and lookups against the BingX perpetual API.

The sibling of ``read_client.py`` and, like OKX's and Bybit's trade clients, the class that
CAN move money. It is built by ``factory.trade_client`` only. Its endpoints and shapes are
the ones ``scripts/check_bingx_write.py`` called live (BX.1, BX.5).

**It speaks the BASE coin.** Sizes need no conversion at BingX; the floor to the step and
the minimums live on ``BingxContract``, so the client sends exactly what it is given.

**The client order id is the attempt's dashed UUID, as it is** (D2). BingX lower-cases a
client id and a UUID4's text already is lower case, so it round-trips unchanged and a lookup
by it finds the order after a crash. It is validated here because it is the only handle that
makes an in-flight order recoverable.

**The stop rides on the opening** as a JSON ``stopLoss`` (D3). Its text is built by hand
from the price text the caller formatted (``BingxContract.format_price``): a float, or
``json.dumps`` of one, would put a different number on the wire than the one computed. The
resting stop carries NO client order id (BX.5), so it is found by symbol and type from
``open_orders``, never from the opening's id.

**A missing order is ONE code.** ``109421`` at HTTP 200 is how BingX says "no such order",
and only that becomes ``None``. Every other failure raises, because the Binance lag taught
that "not found" is not a fact about the order (CLAUDE.md): collapsing the two would
release capital behind a position that may well be open. The same code under a 5xx is not
a lookup answer and raises.

**A position's side is ``positionSide``, never the sign** (D6, BX.5): a one-way short reads
``SHORT`` with a POSITIVE ``positionAmt``. A row with no readable amount fails instead of
reading as flat, and a row whose side is not ``LONG`` or ``SHORT`` fails too.

**A fill has no id of its own** (BX.5). ``BingxFill.fill_id`` builds a stable one from what
BingX returns, and the adapter and the reconciliation reader both use it (D5). Every figure
is read from BingX's own text into ``Decimal``, never through a float.

Whether a refusal is definitive or ambiguous is the adapter's call, from ``refusals.py``.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Protocol

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.instrument import (
    CONTRACTS_PATH,
    BingxContract,
)
from strategy_manager.shared.infrastructure.bingx.market_data import (
    PREMIUM_INDEX_PATH,
    parse_mark_price,
)
from strategy_manager.shared.infrastructure.bingx.refusals import ORDER_NOT_FOUND_CODE

POSITIONS_PATH: Final = "/openApi/swap/v2/user/positions"
DUAL_SIDE_PATH: Final = "/openApi/swap/v1/positionSide/dual"
MARGIN_TYPE_PATH: Final = "/openApi/swap/v2/trade/marginType"
LEVERAGE_PATH: Final = "/openApi/swap/v2/trade/leverage"
ORDER_PATH: Final = "/openApi/swap/v2/trade/order"
OPEN_ORDERS_PATH: Final = "/openApi/swap/v2/trade/openOrders"
FILLS_PATH: Final = "/openApi/swap/v2/trade/allFillOrders"
ALL_ORDERS_PATH: Final = "/openApi/swap/v2/trade/allOrders"
# The most rows ``allOrders`` is asked for; an answer this long may have more behind it.
ORDERS_WINDOW_LIMIT: Final = 1000

# ``allFillOrders`` serves the last 7 days, and a window longer than that is refused.
MAX_FILL_WINDOW_MS: Final = 7 * 24 * 60 * 60 * 1000
# A symbol's fills over a window come in ONE answer with no page. Whether BingX caps it, and
# where, is not verified (BX.7), so an answer this long is refused as possibly cut short. A
# reconciliation window covers minutes around one discrepancy of one market, far below this.
FILL_WINDOW_ROW_CAP: Final = 100

BUY: Final = "BUY"
SELL: Final = "SELL"
SIDES: Final = frozenset({BUY, SELL})
LONG: Final = "LONG"
SHORT: Final = "SHORT"
# One-way mode: both the order's and the leverage's side are BOTH (BX.5).
BOTH: Final = "BOTH"
MARKET: Final = "MARKET"
ISOLATED: Final = "ISOLATED"
CROSSED: Final = "CROSSED"
MARGIN_TYPES: Final = frozenset({ISOLATED, CROSSED})
STOP_MARKET: Final = "STOP_MARKET"
# The mark price, which is what liquidation reads.
STOP_WORKING_TYPE: Final = "MARK_PRICE"
COIN: Final = "COIN"

_CLIENT_ID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PRICE_TEXT: Final = re.compile(r"\d+(\.\d+)?")
_DIGITS: Final = re.compile(r"\d+")
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class BingxTradeTransport(Protocol):
    """What the client needs of ``BingxTransport``: signed reads and writes, and the
    unsigned read for market data."""

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any: ...

    async def get_public(self, path: str, params: Mapping[str, str] | None = None) -> Any: ...

    async def post(self, path: str, params: Mapping[str, str] | None = None) -> Any: ...


@dataclass(frozen=True, slots=True)
class BingxPosition:
    """What the account holds on one symbol: ``side`` is ``LONG`` or ``SHORT`` and
    ``amount`` is always positive, in the base coin (D6).

    ``isolated`` and ``leverage`` are ``None`` when the row does not say, so a caller can
    see a position this system never opens (cross margin) instead of reading it as ours.
    """

    symbol: str
    side: str
    amount: Decimal
    isolated: bool | None
    leverage: Decimal | None


@dataclass(frozen=True, slots=True)
class BingxLeverage:
    """``longLeverage`` and ``shortLeverage`` of a symbol. In one-way mode both move
    together, and the caller reads both back after setting one."""

    long: Decimal
    short: Decimal


@dataclass(frozen=True, slots=True)
class BingxPlacedOrder:
    """What BingX returns when it accepts an order: its id and ours."""

    order_id: str
    client_order_id: str


@dataclass(frozen=True, slots=True)
class BingxOrder:
    """One order, as ``trade/order`` reports it.

    ``average_price`` is ``None`` when BingX sends none; an order that never filled reads
    ``0`` there, which is kept as zero.
    """

    order_id: str
    client_order_id: str
    status: str
    side: str
    executed_quantity: Decimal
    average_price: Decimal | None
    trigger_order_id: str = ""


@dataclass(frozen=True, slots=True)
class BingxOpenOrder:
    """One resting order. The attached stop is the ``STOP_MARKET`` one, with its trigger in
    ``stop_price`` and, as BX.5 saw it, an EMPTY client order id."""

    order_id: str
    client_order_id: str
    type: str
    side: str
    position_side: str
    stop_price: Decimal | None
    working_type: str


@dataclass(frozen=True, slots=True)
class BingxFill:
    """One fill of an order.

    ``fee`` is ``-commission`` (D5): BingX sends a charge as a negative commission, so a
    charge here is POSITIVE, in ``fee_currency`` (USDT on both legs, BX.5). ``quantity`` is
    in the base coin and ``filled_ms`` the time in whole milliseconds.
    """

    order_id: str
    symbol: str
    side: str
    price: Decimal
    quantity: Decimal
    fee: Decimal
    fee_currency: str
    filled_ms: int

    @property
    def fill_id(self) -> str:
        """``<orderId>:<filledTm in ms>:<volume>:<price>``, the id both the adapter and the
        reconciliation reader book under (D5). BingX gives no fill id, so this is built from
        what it returns; the figures are normalized, so a trailing zero BingX adds or drops
        cannot make one fill two."""
        return f"{self.order_id}:{self.filled_ms}:{_plain(self.quantity)}:{_plain(self.price)}"


class BingxTradeClient:
    def __init__(self, transport: BingxTradeTransport) -> None:
        self._transport = transport

    # --- reads -------------------------------------------------------------------

    async def contract(self, symbol: str) -> BingxContract:
        """The symbol's catalogue row, with its rules. The row is matched by symbol: the
        answer is a list and taking another market's row would size by its step."""
        data = await self._transport.get_public(CONTRACTS_PATH, {"symbol": symbol})
        if not isinstance(data, list):
            raise BingxApiError(f"GET {CONTRACTS_PATH} returned no list")
        for row in data:
            if isinstance(row, dict) and row.get("symbol") == symbol:
                return BingxContract.from_wire(row)
        raise BingxApiError(f"BingX does not list {symbol!r} as a perpetual")

    async def mark_price(self, symbol: str) -> Decimal:
        """The current mark, parsed as the public price source parses it (``market_data``),
        so an opening and a simulated fill refuse the same answers."""
        data = await self._transport.get_public(PREMIUM_INDEX_PATH, {"symbol": symbol})
        return parse_mark_price(data, symbol)

    async def positions(self, symbol: str | None = None) -> list[BingxPosition]:
        """The open positions, of one symbol or of the whole account (reconciliation).

        A listed row with a zero amount is dropped (BingX does not list a flat position,
        BX.5, but a closed one must never read as held). A row with no readable amount
        raises rather than reading as flat. Rows are matched by symbol: should BingX ignore
        the filter, another market's position is not this one's.
        """
        params = {} if symbol is None else {"symbol": symbol}
        data = await self._transport.get(POSITIONS_PATH, params)
        held: list[BingxPosition] = []
        for row in _rows(data, "positions", POSITIONS_PATH):
            if symbol is not None and row.get("symbol") != symbol:
                continue
            amount = _decimal(row, "positionAmt", POSITIONS_PATH)
            if amount == 0:
                continue
            side = row.get("positionSide")
            if side not in (LONG, SHORT):
                raise BingxApiError(
                    f"GET {POSITIONS_PATH} returned an unreadable positionSide for "
                    f"{row.get('symbol')}"
                )
            held.append(
                BingxPosition(
                    symbol=str(row.get("symbol") or ""),
                    side=str(side),
                    amount=abs(amount),
                    isolated=_optional_flag(row.get("isolated")),
                    leverage=_optional_decimal(row, "leverage", POSITIONS_PATH),
                )
            )
        return held

    async def dual_side_position(self) -> bool:
        """Whether the account is in hedge mode. ``dualSidePosition`` arrives as TEXT
        (BX.1); anything else raises, so an unreadable mode is never read as one-way."""
        data = await self._transport.get(DUAL_SIDE_PATH, {})
        value = data.get("dualSidePosition") if isinstance(data, dict) else None
        flag = _flag(value) if isinstance(value, str) else None
        if flag is None:
            raise BingxApiError(f"GET {DUAL_SIDE_PATH} returned an unreadable dualSidePosition")
        return flag

    async def margin_type(self, symbol: str) -> str:
        data = await self._transport.get(MARGIN_TYPE_PATH, {"symbol": symbol})
        value = data.get("marginType") if isinstance(data, dict) else None
        if not isinstance(value, str) or not value:
            raise BingxApiError(f"GET {MARGIN_TYPE_PATH} returned an unreadable marginType")
        return value

    async def leverage(self, symbol: str) -> BingxLeverage:
        data = await self._transport.get(LEVERAGE_PATH, {"symbol": symbol})
        if not isinstance(data, dict):
            raise BingxApiError(f"GET {LEVERAGE_PATH} returned no object")
        return BingxLeverage(
            long=_decimal(data, "longLeverage", LEVERAGE_PATH),
            short=_decimal(data, "shortLeverage", LEVERAGE_PATH),
        )

    # --- setting writes ----------------------------------------------------------

    async def set_margin_type(self, symbol: str, margin_type: str) -> None:
        """Sets the symbol's margin type. The caller reads it back: an accepted write is
        not proof the symbol holds it. Not verified live (D7)."""
        if margin_type not in MARGIN_TYPES:
            raise ValueError(f"marginType must be ISOLATED or CROSSED, got {margin_type!r}")
        await self._transport.post(MARGIN_TYPE_PATH, {"symbol": symbol, "marginType": margin_type})

    async def set_leverage(self, symbol: str, leverage: Decimal) -> None:
        """Sets the leverage for both sides, as one-way mode needs (``side`` ``BOTH``). The
        caller reads it back (D7). Not verified live."""
        if leverage <= 0 or leverage != leverage.to_integral_value():
            raise ValueError(f"leverage must be a positive whole number, got {leverage}")
        await self._transport.post(
            LEVERAGE_PATH, {"symbol": symbol, "side": BOTH, "leverage": _plain(leverage)}
        )

    # --- the opening and the close -----------------------------------------------

    async def place_market(  # noqa: PLR0913 -- the order's own fields, keyword-only
        self,
        symbol: str,
        *,
        side: str,
        quantity: Decimal,
        client_order_id: str,
        reduce_only: bool,
        stop_price: str | None = None,
    ) -> BingxPlacedOrder:
        """One market order in the base coin, one-way mode.

        An opening carries its stop (``stop_price``: the trigger as formatted text, on the
        mark price) so the stop exists as soon as the fill does. A reduce-only close
        carries none: a normal close removes the stop by itself (BX.5). Bad input raises
        ``ValueError`` before anything is sent; a refusal raises ``BingxApiError`` with
        BingX's code.

        An acknowledgement with no order id raises an error with NO code and no status,
        which the adapter reads as ambiguous: the order may exist.
        """
        if side not in SIDES:
            raise ValueError(f"side must be 'BUY' or 'SELL', got {side!r}")
        if quantity <= 0:
            raise ValueError(f"quantity must be positive, got {quantity}")
        if not _CLIENT_ID.fullmatch(client_order_id):
            raise ValueError("client_order_id must be a lower-case dashed UUID")
        params = {
            "symbol": symbol,
            "side": side,
            "positionSide": BOTH,
            "type": MARKET,
            "quantity": _plain(quantity),
            "clientOrderId": client_order_id,
        }
        if reduce_only:
            if stop_price is not None:
                raise ValueError("a reduce-only order carries no stop")
            params["reduceOnly"] = "true"
        elif stop_price is not None:
            params["stopLoss"] = _stop_loss(stop_price)
        data = await self._transport.post(ORDER_PATH, params)
        row = _order_row(data)
        order_id = _identifier(row.get("orderId"))
        if not order_id:
            raise BingxApiError(f"POST {ORDER_PATH} returned no orderId")
        return BingxPlacedOrder(
            order_id=order_id, client_order_id=str(row.get("clientOrderId") or client_order_id)
        )

    # --- order, open orders, fills -----------------------------------------------

    async def order(
        self, symbol: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> BingxOrder | None:
        """The order, or ``None`` exactly when BingX answers ``109421`` at HTTP 200."""
        if (client_order_id is None) == (order_id is None):
            raise ValueError("pass exactly one of client_order_id and order_id")
        params = {"symbol": symbol}
        if client_order_id is not None:
            params["clientOrderId"] = client_order_id
        else:
            params["orderId"] = str(order_id)
        try:
            data = await self._transport.get(ORDER_PATH, params)
        except BingxApiError as exc:
            if exc.code == ORDER_NOT_FOUND_CODE and exc.http_status is None:
                return None
            raise
        row = _order_row(data)
        if not row:
            raise BingxApiError(f"GET {ORDER_PATH} returned no order")
        return _order(row, ORDER_PATH)

    async def open_orders(self, symbol: str) -> list[BingxOpenOrder]:
        """The orders resting on the symbol (the attached stop among them, D4)."""
        data = await self._transport.get(OPEN_ORDERS_PATH, {"symbol": symbol})
        return [
            BingxOpenOrder(
                order_id=_required_identifier(row, "orderId", OPEN_ORDERS_PATH),
                client_order_id=str(row.get("clientOrderId") or ""),
                type=str(row.get("type") or ""),
                side=str(row.get("side") or ""),
                position_side=str(row.get("positionSide") or ""),
                stop_price=_optional_decimal(row, "stopPrice", OPEN_ORDERS_PATH),
                working_type=str(row.get("workingType") or ""),
            )
            for row in _rows(data, "orders", OPEN_ORDERS_PATH)
        ]

    async def fills(
        self, symbol: str, order_id: str, *, start_ms: int, end_ms: int
    ) -> list[BingxFill]:
        """The fills of one order over ``[start_ms, end_ms]``, at most 7 days.

        Found by order id because a fill's own ``clientOrderId`` is EMPTY (BX.5), and
        read in the base coin (``tradingUnit`` ``COIN``). A row of another order is
        dropped, never booked. An empty list is "not published yet" or "none", never a
        verdict on the order.
        """
        _check_fill_window(start_ms, end_ms)
        data = await self._transport.get(
            FILLS_PATH,
            {
                "symbol": symbol,
                "tradingUnit": COIN,
                "startTs": str(start_ms),
                "endTs": str(end_ms),
                "orderId": order_id,
            },
        )
        fills: list[BingxFill] = []
        for row in _rows(data, "fill_orders", FILLS_PATH):
            if _required_identifier(row, "orderId", FILLS_PATH) != order_id:
                continue
            fills.append(_fill(row))
        return fills

    async def fills_in_window(self, symbol: str, *, start_ms: int, end_ms: int) -> list[BingxFill]:
        """Every fill of ``symbol`` over ``[start_ms, end_ms]``, of any order, at most 7 days:
        what the reconciliation fill reader books from.

        ``allFillOrders`` takes no page and its row cap is not verified (BX.7). An answer of
        ``FILL_WINDOW_ROW_CAP`` rows or more may have been cut short, and reading it as
        complete would book part of a position without a word, so it raises. A row of another
        symbol is dropped; a row that names none raises, because dropping it could hide a
        fill of this one.
        """
        _check_fill_window(start_ms, end_ms)
        data = await self._transport.get(
            FILLS_PATH,
            {
                "symbol": symbol,
                "tradingUnit": COIN,
                "startTs": str(start_ms),
                "endTs": str(end_ms),
            },
        )
        rows = _rows(data, "fill_orders", FILLS_PATH)
        if len(rows) >= FILL_WINDOW_ROW_CAP:
            raise BingxApiError(
                f"GET {FILLS_PATH} returned {len(rows)} fills for {symbol}, which may be cut "
                f"short at an unverified cap; narrow the window"
            )
        return [_fill(row) for row in rows if _required_text(row, "symbol", FILLS_PATH) == symbol]

    async def orders_in_window(
        self, symbol: str, *, start_ms: int, end_ms: int
    ) -> list[BingxOrder]:
        """Every order of ``symbol`` over ``[start_ms, end_ms]``, at most 7 days, each with
        the order that triggered it.

        BX.7: a fired stop's fills are booked under the order it created, and only that
        order links the two, by naming the stop in its ``triggerOrderId``; the stop's own
        ``triggerOrderId`` names another order. So the order a stop created is found here.
        ``allOrders`` takes ``ORDERS_WINDOW_LIMIT`` rows at most, and an answer that long may
        have been cut short, so it raises rather than miss the order. A row of another
        symbol is dropped; a row that names none raises.
        """
        _check_fill_window(start_ms, end_ms)
        data = await self._transport.get(
            ALL_ORDERS_PATH,
            {
                "symbol": symbol,
                "startTime": str(start_ms),
                "endTime": str(end_ms),
                "limit": str(ORDERS_WINDOW_LIMIT),
            },
        )
        rows = _rows(data, "orders", ALL_ORDERS_PATH)
        if len(rows) >= ORDERS_WINDOW_LIMIT:
            raise BingxApiError(
                f"GET {ALL_ORDERS_PATH} returned {len(rows)} orders for {symbol}, which may be "
                "cut short at its limit; narrow the window"
            )
        return [
            _order(row, ALL_ORDERS_PATH)
            for row in rows
            if _required_text(row, "symbol", ALL_ORDERS_PATH) == symbol
        ]


def _order(row: Mapping[str, Any], path: str) -> BingxOrder:
    return BingxOrder(
        order_id=_required_identifier(row, "orderId", path),
        client_order_id=str(row.get("clientOrderId") or ""),
        status=_required_text(row, "status", path),
        side=str(row.get("side") or ""),
        executed_quantity=_decimal(row, "executedQty", path),
        average_price=_optional_decimal(row, "avgPrice", path),
        trigger_order_id=_trigger_order_id(row),
    )


def _check_fill_window(start_ms: int, end_ms: int) -> None:
    if start_ms < 0 or end_ms < start_ms or end_ms - start_ms > MAX_FILL_WINDOW_MS:
        raise ValueError(
            f"the fills window must run forward and span at most 7 days, got {start_ms}..{end_ms}"
        )


def _order_row(data: Any) -> Mapping[str, Any]:
    """The order object: BingX wraps it as ``{"order": {...}}`` on the order endpoints."""
    if isinstance(data, dict):
        inner = data.get("order")
        return inner if isinstance(inner, dict) else data
    return {}


def _rows(data: Any, key: str, path: str) -> list[Mapping[str, Any]]:
    """The rows of an answer that is a list or an object wrapping one under ``key``.
    ``None`` and an empty wrapper are no rows; anything else is not an answer. An object that
    does not carry ``key`` is refused rather than read as no rows: a renamed wrapper would
    otherwise make every stop look missing and every fill look absent, silently."""
    if isinstance(data, dict):
        if data and key not in data:
            raise BingxApiError(f"GET {path} returned rows under a name other than {key!r}")
        data = data.get(key)
    if data is None:
        return []
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return data
    raise BingxApiError(f"GET {path} returned an answer that is not a list of rows")


def _plain(value: Decimal) -> str:
    """Decimal text with no exponent, which BingX's parser takes."""
    return format(value.normalize(), "f")


def _stop_loss(stop_price: str) -> str:
    """The ``stopLoss`` JSON, with the trigger as the caller's own digits (D3)."""
    if not isinstance(stop_price, str) or not _PRICE_TEXT.fullmatch(stop_price):
        raise ValueError("stop_price must be plain decimal text")
    if Decimal(stop_price) <= 0:
        raise ValueError("stop_price must be positive")
    return (
        f'{{"type":"{STOP_MARKET}","stopPrice":{stop_price},"workingType":"{STOP_WORKING_TYPE}"}}'
    )


def _flag(text: str) -> bool | None:
    lowered = text.strip().lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    return None


def _optional_flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return _flag(value) if isinstance(value, str) else None


def _identifier(value: Any) -> str:
    """An order id as text. BingX sends 19 digits, as a number or as text; a float would
    have lost digits already."""
    if isinstance(value, (bool, float)):
        return ""
    if isinstance(value, (int, str)):
        return str(value).strip()
    return ""


def _trigger_order_id(row: Mapping[str, Any]) -> str:
    """The order a fired stop created, which holds its fills (BX.7), or ``""``. An absent id
    may arrive as zero, as ``positionID`` did on a stop's row, and zero names no order."""
    value = _identifier(row.get("triggerOrderId"))
    return "" if value == "0" else value


def _required_identifier(row: Mapping[str, Any], field: str, path: str) -> str:
    value = _identifier(row.get(field))
    if not value:
        raise BingxApiError(f"GET {path} returned an unreadable {field}")
    return value


def _required_text(row: Mapping[str, Any], field: str, path: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise BingxApiError(f"GET {path} returned an unreadable {field}")
    return value


def _decimal(row: Mapping[str, Any], field: str, path: str) -> Decimal:
    """A figure BingX sends as text, or as a JSON number (re-read through the digits it
    wrote, never a binary value); never a bool."""
    value = row.get(field)
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise InvalidOperation
        text = str(value).strip()
        if not text:
            raise InvalidOperation
        number = Decimal(text)
        if not number.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise BingxApiError(f"GET {path} returned an unreadable {field}") from None
    return number


def _optional_decimal(row: Mapping[str, Any], field: str, path: str) -> Decimal | None:
    """``None`` for a figure BingX leaves out or sends empty; anything else must parse."""
    if row.get(field) in (None, ""):
        return None
    return _decimal(row, field, path)


def _filled_ms(row: Mapping[str, Any]) -> int:
    """``filledTm`` as whole milliseconds: an ISO time in UTC (BX.5), or already
    milliseconds. A time with no zone is read as UTC, which is what ``filledTm`` is."""
    value = row.get("filledTm")
    try:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if not isinstance(value, str) or not value.strip():
            raise ValueError
        text = value.strip()
        if _DIGITS.fullmatch(text):
            return int(text)
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise BingxApiError(f"GET {FILLS_PATH} returned an unreadable filledTm") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return (moment - _EPOCH) // timedelta(milliseconds=1)


def _fill(row: Mapping[str, Any]) -> BingxFill:
    commission = _decimal(row, "commission", FILLS_PATH)
    return BingxFill(
        order_id=_required_identifier(row, "orderId", FILLS_PATH),
        symbol=str(row.get("symbol") or ""),
        side=_required_text(row, "side", FILLS_PATH),
        price=_decimal(row, "price", FILLS_PATH),
        quantity=_decimal(row, "volume", FILLS_PATH),
        fee=Decimal(0) - commission,
        fee_currency=_required_text(row, "currency", FILLS_PATH),
        filled_ms=_filled_ms(row),
    )
