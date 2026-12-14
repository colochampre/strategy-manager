"""Order placement, leverage and lookups against the OKX V5 API.

The sibling of ``read_client.py`` and, like Bybit's trade client, the class that
CAN move money. It composes the read client for the account's modes rather than
re-parsing them, and it is built by ``factory.trade_client`` only.

**It speaks CONTRACTS.** Every size in and out of here is OKX's own unit; the
conversion to and from the base coin lives on ``OkxInstrument``, so a caller
cannot send a base size by accident.

**Fills and lookups hang off ids this system chose.** The client order id is the
UUID's 32 hex digits (``51000`` for the dashed 36, probe OKX.4), validated here
because it is the only handle that makes an in-flight order recoverable after a
crash. The stop rides on the opening (``attachAlgoOrds``), under an
``attachAlgoClOrdId`` of our own, so a stop can be read back even when the
opening's answer was lost.

**A missing order is ONE code.** ``51603`` is how OKX says "no such order", on
the order and algo lookups alike, and only that becomes ``None``. Every other
failure raises, because the Binance lag taught that "not found" is not a fact
about the order (CLAUDE.md): collapsing the two would release capital behind a
position that may well be open. A cancelled stop reads exactly like one that
never existed (OKX.4); a FIRED one stays readable (OKX.6b).

**A refusal names its reason per item.** OKX answers a refused order ``code 1``
with an empty ``msg`` and the reason on the row; ``OkxApiError.item_code``
carries it (``50123``: the key does not trade that coin, at HTTP 401). The
adapter, not this client, decides which are definitive.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument
from strategy_manager.shared.infrastructure.okx.read_client import OkxReadOnlyClient
from strategy_manager.shared.infrastructure.okx.redaction import redact
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport

INSTRUMENTS_PATH: Final = "/api/v5/public/instruments"
MARK_PRICE_PATH: Final = "/api/v5/public/mark-price"
POSITIONS_PATH: Final = "/api/v5/account/positions"
LEVERAGE_INFO_PATH: Final = "/api/v5/account/leverage-info"
SET_LEVERAGE_PATH: Final = "/api/v5/account/set-leverage"
PLACE_ORDER_PATH: Final = "/api/v5/trade/order"
ORDER_PATH: Final = "/api/v5/trade/order"
FILLS_PATH: Final = "/api/v5/trade/fills"
FILLS_HISTORY_PATH: Final = "/api/v5/trade/fills-history"
# OKX's own page size ceiling for the fill lists.
FILLS_PAGE_LIMIT: Final = 100
ALGO_ORDER_PATH: Final = "/api/v5/trade/order-algo"
ALGO_HISTORY_PATH: Final = "/api/v5/trade/orders-algo-history"
ALGO_PENDING_PATH: Final = "/api/v5/trade/orders-algo-pending"

SWAP: Final = "SWAP"
ISOLATED: Final = "isolated"
NET: Final = "net"
CONDITIONAL: Final = "conditional"
# OKX's own code for a lookup that found nothing, at HTTP 200 (probe OKX.4).
ORDER_NOT_FOUND_CODE: Final = "51603"
ROW_OK: Final = "0"
# A market stop: ``-1`` as the order price means "at market" once triggered.
STOP_MARKET_PRICE: Final = "-1"
# The mark price, which is what liquidation reads (OKX.6b fired on it).
STOP_TRIGGER_TYPE: Final = "mark"
SIDES: Final = frozenset({"buy", "sell"})

_CLIENT_ID: Final = re.compile(r"[0-9a-fA-F]{32}")


@dataclass(frozen=True, slots=True)
class OkxAccountModes:
    """``acctLv`` and ``posMode`` of ``account/config``, as the venue spells them.

    ``acctLv`` ``2`` is futures mode (``1`` is spot and cannot trade perpetuals);
    ``posMode`` ``net_mode`` is one-way. Both are read, never switched.
    """

    account_level: str
    position_mode: str


@dataclass(frozen=True, slots=True)
class OkxPosition:
    """What the account holds on one instrument, in signed contracts.

    **Open means ``pos`` is not zero** (D5): OKX keeps listing a closed position
    as a row with ``pos: "0"`` and most fields empty (OKX.6). ``margin_mode`` and
    ``position_side`` are kept so a caller can see a position this system never
    opens (cross, or one side of a hedged account) instead of reading it as flat.
    """

    contracts: Decimal
    margin_mode: str
    position_side: str

    @property
    def is_flat(self) -> bool:
        return self.contracts == 0

    @property
    def is_isolated_net(self) -> bool:
        """Whether an open position is the kind this system opens: isolated, one-way."""
        return self.margin_mode == ISOLATED and self.position_side == NET


@dataclass(frozen=True, slots=True)
class OkxPlacedOrder:
    """What OKX returns when it accepts an order: its id and ours."""

    order_id: str
    client_order_id: str


@dataclass(frozen=True, slots=True)
class OkxOrder:
    """One order, as ``trade/order`` reports it.

    ``average_price`` is ``None`` until something filled; ``fee`` is negative when
    it is a charge, in ``fee_currency`` (USDT on both legs, OKX.6).
    """

    order_id: str
    client_order_id: str
    state: str
    side: str
    average_price: Decimal | None
    filled_contracts: Decimal
    fee: Decimal
    fee_currency: str


@dataclass(frozen=True, slots=True)
class OkxFill:
    """One fill. ``sub_type`` ``1`` opened and ``2`` closed (OKX.6); ``fee`` is
    negative when it is a charge; ``contracts`` is in the contract unit."""

    trade_id: str
    order_id: str
    side: str
    price: Decimal
    contracts: Decimal
    fee: Decimal
    fee_currency: str
    sub_type: str
    timestamp_ms: int
    bill_id: str = ""


@dataclass(frozen=True, slots=True)
class OkxHeldPosition:
    """One open row of the account-wide position list: the instrument it is on and
    what is held there."""

    inst_id: str
    position: OkxPosition


@dataclass(frozen=True, slots=True)
class OkxAlgoOrder:
    """One conditional (stop) order.

    ``order_ids`` is ``ordIdList``: the orders a FIRED stop placed, from which
    its fills are read (OKX.6b). ``actual_size`` is ``actualSz``, empty until it
    fires; ``trigger_price`` is ``slTriggerPx``.
    """

    inst_id: str
    algo_id: str
    algo_client_order_id: str
    state: str
    order_ids: tuple[str, ...]
    actual_size: Decimal | None
    trigger_price: Decimal | None


class OkxTradeClient:
    def __init__(self, transport: OkxTransport) -> None:
        self._transport = transport
        self._reader = OkxReadOnlyClient(transport)

    # --- reads -------------------------------------------------------------------

    async def instrument(self, inst_id: str) -> OkxInstrument:
        """The instrument's rules, or a refusal when this system does not serve it."""
        rows = await self._transport.get(INSTRUMENTS_PATH, {"instType": SWAP, "instId": inst_id})
        row = _first_row(rows)
        if row is None:
            raise OkxApiError(f"OKX does not list {inst_id!r} as a perpetual")
        return OkxInstrument.from_wire(row)

    async def mark_price(self, inst_id: str) -> Decimal:
        rows = await self._transport.get(MARK_PRICE_PATH, {"instType": SWAP, "instId": inst_id})
        row = _first_row(rows)
        if row is None:
            raise OkxApiError(f"GET {MARK_PRICE_PATH} returned no row for {inst_id}")
        return _decimal(row, "markPx", MARK_PRICE_PATH)

    async def account_modes(self) -> OkxAccountModes:
        config = await self._reader.account_config()
        return OkxAccountModes(
            account_level=str(config.get("acctLv") or ""),
            position_mode=str(config.get("posMode") or ""),
        )

    async def position(self, inst_id: str) -> OkxPosition:
        """The signed contracts held; flat when no row is open.

        A refused read raises rather than reading as flat. Two open rows (a
        hedged account holds one per side) are refused, not summed: they would
        net to a size that exists nowhere.
        """
        rows = await self._transport.get(POSITIONS_PATH, {"instType": SWAP, "instId": inst_id})
        held = [
            row
            for row in rows
            if isinstance(row, dict) and _decimal(row, "pos", POSITIONS_PATH) != 0
        ]
        if len(held) > 1:
            raise OkxApiError(f"GET {POSITIONS_PATH} returned more than one open row for {inst_id}")
        if not held:
            return OkxPosition(contracts=Decimal(0), margin_mode="", position_side="")
        row = held[0]
        return OkxPosition(
            contracts=_decimal(row, "pos", POSITIONS_PATH),
            margin_mode=str(row.get("mgnMode") or ""),
            position_side=str(row.get("posSide") or ""),
        )

    async def positions(self) -> list[OkxHeldPosition]:
        """Every open SWAP position of the account, in one call (reconciliation).

        A row with ``pos`` 0 is dropped: OKX keeps listing a closed position (D5).
        An unreadable ``pos`` raises rather than reading as flat, as in
        ``position``. Margin mode and side are kept so a position this system
        never opens (cross, one side of a hedged account) is still visible.
        """
        rows = await self._transport.get(POSITIONS_PATH, {"instType": SWAP})
        held: list[OkxHeldPosition] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            contracts = _decimal(row, "pos", POSITIONS_PATH)
            if contracts == 0:
                continue
            held.append(
                OkxHeldPosition(
                    inst_id=str(row.get("instId") or ""),
                    position=OkxPosition(
                        contracts=contracts,
                        margin_mode=str(row.get("mgnMode") or ""),
                        position_side=str(row.get("posSide") or ""),
                    ),
                )
            )
        return held

    async def fills_history(
        self, inst_id: str, begin_ms: int, end_ms: int, *, max_pages: int
    ) -> list[OkxFill]:
        """Every fill of one instrument between ``begin_ms`` and ``end_ms``.

        Reads ``fills-history``, which reaches 3 months back; ``fills`` (used for a
        single order) reaches only 3 days, too short for a reconciliation window.
        Pages newest first with ``after`` set to the last ``billId`` until a page
        comes back shorter than the limit. Bounded by ``max_pages``: silently
        truncating the list would under-book a close, so the bound RAISES, as
        Bybit's window read does. ``begin``/``end`` are documented as filters on
        the fill's ``ts``; that was not confirmed live.
        """
        fills: list[OkxFill] = []
        after = ""
        for _ in range(max_pages):
            params = {
                "instType": SWAP,
                "instId": inst_id,
                "begin": str(begin_ms),
                "end": str(end_ms),
                "limit": str(FILLS_PAGE_LIMIT),
            }
            if after:
                params["after"] = after
            rows = [
                row
                for row in await self._transport.get(FILLS_HISTORY_PATH, params)
                if isinstance(row, dict)
            ]
            fills.extend(_fill(row, FILLS_HISTORY_PATH) for row in rows)
            if len(rows) < FILLS_PAGE_LIMIT:
                return fills
            after = str(rows[-1].get("billId") or "")
            if not after:
                raise OkxApiError(
                    f"GET {FILLS_HISTORY_PATH} returned a full page with no billId to page on"
                )
        raise OkxApiError(
            f"GET {FILLS_HISTORY_PATH} for {inst_id} did not end within {max_pages} pages of "
            f"{FILLS_PAGE_LIMIT}; truncating here risks under-booking a close"
        )

    async def isolated_leverage(self, inst_id: str) -> Decimal:
        """The isolated leverage the instrument holds.

        Matched by ``instId``: taking the first entry would read another
        market's leverage, the failure Pionex's list answer taught.
        """
        rows = await self._transport.get(
            LEVERAGE_INFO_PATH, {"instId": inst_id, "mgnMode": ISOLATED}
        )
        for row in rows:
            if isinstance(row, dict) and row.get("instId") == inst_id:
                return _decimal(row, "lever", LEVERAGE_INFO_PATH)
        raise OkxApiError(f"GET {LEVERAGE_INFO_PATH} returned no leverage for {inst_id}")

    # --- writes ------------------------------------------------------------------

    async def set_isolated_leverage(self, inst_id: str, leverage: Decimal) -> None:
        """Sets the isolated leverage. The caller reads it back: a write that was
        accepted is not proof the instrument holds it."""
        await self._transport.post(
            SET_LEVERAGE_PATH,
            {"instId": inst_id, "lever": _plain(leverage), "mgnMode": ISOLATED},
        )

    async def place_market(  # noqa: PLR0913 -- the order's own fields, keyword-only
        self,
        inst_id: str,
        *,
        side: str,
        contracts: Decimal,
        client_order_id: str,
        reduce_only: bool,
        stop_trigger: Decimal | None = None,
        stop_client_order_id: str | None = None,
    ) -> OkxPlacedOrder:
        """One isolated market order, in contracts.

        An opening carries its stop (``attachAlgoOrds``, a market stop on the
        mark price) so the stop exists as soon as the fill does. A reduce-only
        close carries none: a normal close removes the stop by itself (OKX.6).
        Bad input raises ``ValueError`` before anything is sent; a refusal
        raises ``OkxApiError`` with the per-item code.
        """
        if side not in SIDES:
            raise ValueError(f"side must be 'buy' or 'sell', got {side!r}")
        _check_client_id(client_order_id, "client_order_id")
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": ISOLATED,
            "side": side,
            "ordType": "market",
            "sz": _plain(contracts),
            "clOrdId": client_order_id,
        }
        if reduce_only:
            if stop_trigger is not None:
                raise ValueError("a reduce-only order carries no stop")
            body["reduceOnly"] = True
        elif stop_trigger is not None:
            if stop_client_order_id is None:
                raise ValueError("a stop needs its stop_client_order_id")
            _check_client_id(stop_client_order_id, "stop_client_order_id")
            body["attachAlgoOrds"] = [
                {
                    "attachAlgoClOrdId": stop_client_order_id,
                    "slTriggerPx": _plain(stop_trigger),
                    "slOrdPx": STOP_MARKET_PRICE,
                    "slTriggerPxType": STOP_TRIGGER_TYPE,
                }
            ]
        rows = await self._transport.post(PLACE_ORDER_PATH, body)
        row = _first_row(rows)
        if row is None:
            raise OkxApiError(f"POST {PLACE_ORDER_PATH} returned no row")
        _raise_if_row_refused(row, f"POST {PLACE_ORDER_PATH}")
        return OkxPlacedOrder(
            order_id=str(row.get("ordId") or ""),
            client_order_id=str(row.get("clOrdId") or client_order_id),
        )

    # --- order, fills, algo orders ---------------------------------------------------

    async def order(
        self, inst_id: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> OkxOrder | None:
        """The order, or ``None`` exactly when OKX answers ``51603``."""
        if (client_order_id is None) == (order_id is None):
            raise ValueError("pass exactly one of client_order_id and order_id")
        params = {"instId": inst_id}
        if client_order_id is not None:
            params["clOrdId"] = client_order_id
        else:
            params["ordId"] = str(order_id)
        rows = await self._lookup(ORDER_PATH, params)
        if rows is None:
            return None
        row = _first_row(rows)
        if row is None:
            raise OkxApiError(f"GET {ORDER_PATH} returned no row")
        average = _optional_decimal(row, "avgPx", ORDER_PATH)
        return OkxOrder(
            order_id=str(row.get("ordId") or ""),
            client_order_id=str(row.get("clOrdId") or ""),
            state=str(row.get("state") or ""),
            side=str(row.get("side") or ""),
            average_price=average,
            filled_contracts=_optional_decimal(row, "accFillSz", ORDER_PATH) or Decimal(0),
            fee=_optional_decimal(row, "fee", ORDER_PATH) or Decimal(0),
            fee_currency=str(row.get("feeCcy") or ""),
        )

    async def fills(self, inst_id: str, order_id: str) -> list[OkxFill]:
        """The fills of one order. An empty list is "not published yet" or "none",
        never a verdict on the order."""
        rows = await self._transport.get(
            FILLS_PATH, {"instType": SWAP, "instId": inst_id, "ordId": order_id}
        )
        return [_fill(row) for row in rows if isinstance(row, dict)]

    async def algo_order(self, algo_client_order_id: str) -> OkxAlgoOrder | None:
        """A stop by the client id we gave it, or ``None`` exactly on ``51603``.

        ``None`` therefore covers a stop that was cancelled and one that never
        existed alike (OKX.4); a fired one stays readable (OKX.6b).
        """
        rows = await self._lookup(ALGO_ORDER_PATH, {"algoClOrdId": algo_client_order_id})
        if rows is None:
            return None
        row = _first_row(rows)
        if row is None:
            raise OkxApiError(f"GET {ALGO_ORDER_PATH} returned no row")
        return _algo_order(row, ALGO_ORDER_PATH)

    async def algo_history(self, algo_id: str) -> OkxAlgoOrder | None:
        """A stop that is no longer pending, by OKX's own ``algoId``; ``None``
        when the history holds no row for it."""
        rows = await self._transport.get(
            ALGO_HISTORY_PATH, {"ordType": CONDITIONAL, "algoId": algo_id}
        )
        row = _first_row(rows)
        return None if row is None else _algo_order(row, ALGO_HISTORY_PATH)

    async def pending_stops(self, inst_id: str) -> list[OkxAlgoOrder]:
        """The conditional orders still resting on the instrument."""
        rows = await self._transport.get(
            ALGO_PENDING_PATH, {"ordType": CONDITIONAL, "instId": inst_id}
        )
        return [_algo_order(row, ALGO_PENDING_PATH) for row in rows if isinstance(row, dict)]

    async def _lookup(self, path: str, params: Mapping[str, str]) -> list[Any] | None:
        """A GET whose ``51603`` means "no such order" and nothing else does."""
        try:
            return await self._transport.get(path, params)
        except OkxApiError as exc:
            if ORDER_NOT_FOUND_CODE in (exc.code, exc.item_code):
                return None
            raise


def _first_row(rows: list[Any]) -> Mapping[str, Any] | None:
    if rows and isinstance(rows[0], dict):
        return rows[0]
    return None


def _check_client_id(value: str, name: str) -> None:
    """OKX takes up to 32 alphanumerics and refuses a dashed UUID with ``51000``;
    the id is the UUID's 32 hex digits, asserted rather than assumed."""
    if not _CLIENT_ID.fullmatch(value):
        raise ValueError(f"{name} must be exactly 32 hex digits")


def _plain(value: Decimal) -> str:
    """Decimal text with no exponent, which OKX's parser takes."""
    text = format(value.normalize(), "f")
    return text


def _raise_if_row_refused(row: Mapping[str, Any], what: str) -> None:
    code = str(row.get("sCode") if row.get("sCode") is not None else ROW_OK)
    if code != ROW_OK:
        message = redact(str(row.get("sMsg") or "refused by OKX"))
        raise OkxApiError(
            f"{what} was refused: {code} {message}",
            code=ROW_OK,
            item_code=code,
            item_message=message,
        )


def _decimal(row: Mapping[str, Any], field: str, path: str) -> Decimal:
    value = row.get(field)
    try:
        if not isinstance(value, str) or not value.strip():
            raise InvalidOperation
        number = Decimal(value)
        if not number.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise OkxApiError(f"GET {path} returned an unreadable {field}") from None
    return number


def _optional_decimal(row: Mapping[str, Any], field: str, path: str) -> Decimal | None:
    """``None`` for the empty string OKX sends for a figure that does not exist yet;
    anything else must parse."""
    if row.get(field) in (None, ""):
        return None
    return _decimal(row, field, path)


def _fill(row: Mapping[str, Any], path: str = FILLS_PATH) -> OkxFill:
    try:
        timestamp = int(str(row.get("ts") or "0"))
    except ValueError:
        raise OkxApiError(f"GET {path} returned an unreadable ts") from None
    return OkxFill(
        trade_id=str(row.get("tradeId") or ""),
        order_id=str(row.get("ordId") or ""),
        side=str(row.get("side") or ""),
        price=_decimal(row, "fillPx", path),
        contracts=_decimal(row, "fillSz", path),
        fee=_optional_decimal(row, "fee", path) or Decimal(0),
        fee_currency=str(row.get("feeCcy") or ""),
        sub_type=str(row.get("subType") or ""),
        timestamp_ms=timestamp,
        bill_id=str(row.get("billId") or ""),
    )


def _algo_order(row: Mapping[str, Any], path: str) -> OkxAlgoOrder:
    listed = row.get("ordIdList")
    order_ids = tuple(str(item) for item in listed if item) if isinstance(listed, list) else ()
    return OkxAlgoOrder(
        inst_id=str(row.get("instId") or ""),
        algo_id=str(row.get("algoId") or ""),
        algo_client_order_id=str(row.get("algoClOrdId") or ""),
        state=str(row.get("state") or ""),
        order_ids=order_ids,
        actual_size=_optional_decimal(row, "actualSz", path),
        trigger_price=_optional_decimal(row, "slTriggerPx", path),
    )
