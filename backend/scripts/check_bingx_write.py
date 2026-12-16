"""Manual check: opens and closes a REAL one-way short on BingX to see what the venue answers.

This is NOT a test. It needs a real API credential (CLAUDE.md rule 1) and, with ``--confirm``,
it WRITES to a real account: it makes a symbol's margin type ISOLATED, sets its leverage, opens a
short at market at the smallest size the venue allows, closes it, and puts the settings back. The
round trip costs a few cents in fees; the position lives for seconds.

**It previews by default and only writes with ``--confirm``.** The preview sends GETs only.

**Why it exists (bingx BX.5).** The read probe (BX.1) saw the account and BX.4 moved money into
the perpetual wallet; nothing has traded on BingX yet. Before the execution adapter is specified,
these are seen on the real venue:

  - whether the VPS has an IPv6 route to BingX (no address is printed);
  - the margin type and leverage writes, and that they read back;
  - how a one-way short reads (``positionSide``, the sign of ``positionAmt``);
  - the stop attached to the opening as a JSON ``stopLoss`` (``STOP_MARKET`` on the mark price),
    how it rests in ``openOrders`` and whether it still rests after the close;
  - whether ``equity`` is in USDT (balance plus unrealized PnL) or a USD valuation;
  - whether BingX refuses a reduce-only close that REUSES the opening's client order id;
  - how a flat position reads, and what the fills carry (fee and its sign, realized PnL, every
    field name).

The account must be one-way (``dualSidePosition`` false: the system never switches it, the user
does in BingX's interface), hold no position and no open order on the symbol, and accept openings
over the API, and the margin the opening needs must be within 80% of the available margin, or
nothing is written. The stop sits ``--distance`` above the mark price (30% by default).

**An opening is never retried.** If anything fails once the opening was sent, including an unknown
outcome of the opening itself, the position is read and a reduce-only BUY close is sent; a position
that cannot be confirmed flat ends the run with the words CLOSE BY HAND, a stop that cannot be
cancelled with CANCEL BY HAND. An empty position read is not taken as flat while the opening may
have filled (a read can lag the write, CLAUDE.md "a lookup lags the write"): the opening is looked
up by its client order id and the position read again, and if it still cannot be seen the stop is
left resting and the run says CLOSE BY HAND. The settings are put back unless a position may still
be open (a failed restore is reported, never raised). A fired stop is not exercised here: it needs
the price to move.

Nothing printed carries a key, an IP, an account id, an order or position id or a client order id:
ids are printed as their length, and every venue message is redacted.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_bingx_write.py --user-email <e-mail>              # preview
    uv run python scripts/check_bingx_write.py --user-email <e-mail> --confirm
    uv run python scripts/check_bingx_write.py --user-email <e-mail> --fills    # read only
    (--symbol, --leverage 1..5, --distance 0.10..0.50 and --minutes 1..10080, the window --fills
    reads, 120 by default, are optional)

``--fills`` sends one GET, the symbol's fills over the last ``--minutes``, and prints each fill
field by field as BingX names it, ids as their length. It writes nothing and cannot be combined
with ``--confirm``.
"""

import argparse
import asyncio
import json
import re
import socket
import sys
import time
from collections.abc import Awaitable, Callable
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Final, NamedTuple, Protocol
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from probe_credentials import add_user_email_argument, announce, vault_credentials

from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.bingx import EXCHANGE
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.factory import signed_transport
from strategy_manager.shared.infrastructure.bingx.http import bingx_http_client
from strategy_manager.shared.infrastructure.bingx.redaction import redact
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from strategy_manager.shared.infrastructure.bingx.transport import BingxTransport

DEFAULT_SYMBOL: Final = "SOL-USDT"
DEFAULT_LEVERAGE: Final = 2
MAX_LEVERAGE: Final = 5
DEFAULT_DISTANCE: Final = Decimal("0.30")
MIN_DISTANCE: Final = Decimal("0.10")
MAX_DISTANCE: Final = Decimal("0.50")
SYMBOL_PATTERN: Final = re.compile(r"^[A-Z0-9]+-USDT$")

COIN: Final = "USDT"
NO_NEW_POSITIONS: Final = "25"
MARGIN_SAFETY: Final = Decimal("0.8")
NOTIONAL_SAFETY: Final = Decimal("1.1")
FILL_WINDOW_MS: Final = 60_000
SETTLE_SECONDS: Final = 1.0
ORDER_READS: Final = 3
TERMINAL_STATUSES: Final = frozenset({"FILLED", "PARTIALLYFILLED", "CANCELLED", "FAILED"})

CONTRACTS: Final = "/openApi/swap/v2/quote/contracts"
PREMIUM_INDEX: Final = "/openApi/swap/v2/quote/premiumIndex"
DUAL_SIDE: Final = "/openApi/swap/v1/positionSide/dual"
MARGIN_TYPE: Final = "/openApi/swap/v2/trade/marginType"
LEVERAGE: Final = "/openApi/swap/v2/trade/leverage"
POSITIONS: Final = "/openApi/swap/v2/user/positions"
OPEN_ORDERS: Final = "/openApi/swap/v2/trade/openOrders"
ORDER: Final = "/openApi/swap/v2/trade/order"
BALANCE: Final = "/openApi/swap/v3/user/balance"
FILLS: Final = "/openApi/swap/v2/trade/allFillOrders"
# allFillOrders serves the last 7 days.
MAX_FILL_MINUTES: Final = 7 * 24 * 60
DEFAULT_FILL_MINUTES: Final = 120


class WriteVenue(Protocol):
    """BingX as this probe uses it. ``public`` is an unsigned GET; ``signed`` sends the method
    with the signed query in the URL. Both answer the envelope's ``data``."""

    async def public(self, path: str, params: dict[str, str]) -> Any: ...

    async def signed(self, method: str, path: str, params: dict[str, str]) -> Any: ...


class LiveBingx:
    """The real venue: the signed transport, plus an unsigned GET for the public market data."""

    def __init__(self, http: httpx.AsyncClient, transport: BingxTransport) -> None:
        self._http = http
        self._transport = transport

    async def public(self, path: str, params: dict[str, str]) -> Any:
        try:
            response = await self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise BingxApiError(f"GET {path} failed: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            body = None
        status = None if response.status_code == httpx.codes.OK else response.status_code
        if isinstance(body, dict) and "code" in body:
            code = str(body["code"])
            if code != "0" or status is not None:
                message = redact(str(body.get("msg") or f"GET {path} was refused by BingX"))
                raise BingxApiError(f"{code} {message}", code=code, http_status=status)
            return body.get("data")
        raise BingxApiError(f"GET {path} returned a body that is not the envelope")

    async def signed(self, method: str, path: str, params: dict[str, str]) -> Any:
        if method == "GET":
            return await self._transport.get(path, params)
        if method == "POST":
            return await self._transport.post(path, params)
        if method == "DELETE":
            return await self._transport.delete(path, params)
        raise ValueError(f"unsupported method {method}")


async def ipv6_route(host: str, port: int = 443, timeout: float = 5.0) -> str:
    """Whether this machine reaches ``host`` over IPv6, without printing an address."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, family=socket.AF_INET6, type=socket.SOCK_STREAM)
    except OSError:
        return "absent"
    if not infos:
        return "absent"
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, family=socket.AF_INET6), timeout
        )
    except Exception as exc:
        return f"connect failed: {type(exc).__name__}"
    writer.close()
    return "present"


def args_refusal(symbol: str, leverage: int, distance: Decimal) -> str | None:
    """Why an argument typed at the terminal is refused before anything is read, or None."""
    if SYMBOL_PATTERN.match(symbol) is None:
        return f"the symbol must be spelled COIN-USDT, like {DEFAULT_SYMBOL}"
    if not 1 <= leverage <= MAX_LEVERAGE:
        return f"the leverage must be between 1 and {MAX_LEVERAGE}"
    if not distance.is_finite() or not MIN_DISTANCE <= distance <= MAX_DISTANCE:
        return f"the distance must be between {MIN_DISTANCE} and {MAX_DISTANCE}"
    return None


# -- reading what the venue answers -------------------------------------------------------------


def _id_len(value: Any) -> str:
    return f"<{len(str(value))} chars>"


def _fill_line(fill: dict[str, Any]) -> str:
    """Every field of a fill as BingX names it, in name order, and nothing parsed: the first
    live run stopped on a ``fee`` that was not a number. A field named like an id is printed
    as its length."""
    parts = (
        f"{name}={_id_len(fill[name]) if name.lower().endswith('id') else fill[name]}"
        for name in sorted(fill)
    )
    return "  fill: " + " ".join(parts)


def _field(row: dict[str, Any], name: str) -> Any:
    if name not in row or row[name] is None:
        raise BingxApiError(f"an answer is missing {name}")
    return row[name]


def _dec(value: Any, name: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise BingxApiError(f"{name} is not a number") from None
    if not number.is_finite():
        raise BingxApiError(f"{name} is not a number")
    return number


def _flag(value: Any, name: str) -> bool:
    text = str(value).strip().lower()
    if text not in ("true", "false"):
        raise BingxApiError(f"{name} is neither true nor false")
    return text == "true"


def _rows(data: Any) -> list[dict[str, Any]]:
    """The rows of an answer that is a list or an object wrapping one list."""
    if data is None:
        return []
    if isinstance(data, dict):
        lists = [value for value in data.values() if isinstance(value, list)]
        if len(lists) == 1:
            return _rows(lists[0])
        if all(value is None for value in data.values()):
            return []
        raise BingxApiError("an answer that is not a list of rows")
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return list(data)
    raise BingxApiError("an answer that is not a list of rows")


def _one(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        inner = data.get("order")
        return inner if isinstance(inner, dict) else data
    raise BingxApiError("an answer that is not an object")


def _kind(data: Any) -> str:
    if isinstance(data, list):
        return "list"
    return "object" if isinstance(data, dict) else "empty answer"


def _open_positions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # A row without an amount is not read as flat: it fails as "not a number".
    return [row for row in rows if _dec(row.get("positionAmt"), "positionAmt") != 0]


def _sign(number: Decimal) -> str:
    return "negative" if number < 0 else "positive" if number > 0 else "zero"


class Snapshot(NamedTuple):
    contract: dict[str, Any]
    mark: Decimal
    dual: bool
    margin_type: str
    long_leverage: int
    short_leverage: int
    positions: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    wallet: dict[str, Any] | None


async def _read_snapshot(venue: WriteVenue, symbol: str) -> Snapshot:
    contracts = _rows(await venue.public(CONTRACTS, {}))
    contract = next((row for row in contracts if row.get("symbol") == symbol), None)
    if contract is None:
        raise BingxApiError(f"{symbol} is not in the catalogue")
    premium = await venue.public(PREMIUM_INDEX, {"symbol": symbol})
    mark = _dec(_field(_one(premium), "markPrice"), "markPrice")
    if mark <= 0:
        raise BingxApiError("markPrice is not positive")
    dual = _flag(
        _field(_one(await venue.signed("GET", DUAL_SIDE, {})), "dualSidePosition"),
        "dualSidePosition",
    )
    query = {"symbol": symbol}
    margin_type = str(_field(_one(await venue.signed("GET", MARGIN_TYPE, query)), "marginType"))
    leverage = _one(await venue.signed("GET", LEVERAGE, query))
    positions = _rows(await venue.signed("GET", POSITIONS, query))
    orders = _rows(await venue.signed("GET", OPEN_ORDERS, query))
    wallet = _usdt_row(await venue.signed("GET", BALANCE, {}))
    return Snapshot(
        contract=contract,
        mark=mark,
        dual=dual,
        margin_type=margin_type,
        long_leverage=int(_dec(_field(leverage, "longLeverage"), "longLeverage")),
        short_leverage=int(_dec(_field(leverage, "shortLeverage"), "shortLeverage")),
        positions=positions,
        orders=orders,
        wallet=wallet,
    )


def _usdt_row(data: Any) -> dict[str, Any] | None:
    return next((row for row in _rows(data) if str(row.get("asset", "")).upper() == COIN), None)


def _available(wallet: dict[str, Any] | None) -> Decimal:
    if wallet is None:
        return Decimal(0)
    return _dec(_field(wallet, "availableMargin"), "availableMargin")


# -- sizing and refusals ------------------------------------------------------------------------


def order_quantity(contract: dict[str, Any], mark: Decimal) -> Decimal:
    """The smallest multiple of the quantity step that meets both the minimum quantity and the
    minimum notional (with a 10% margin over it)."""
    step = Decimal(1).scaleb(-int(_dec(_field(contract, "quantityPrecision"), "quantityPrecision")))
    minimum = _dec(_field(contract, "tradeMinQuantity"), "tradeMinQuantity")
    notional = _dec(_field(contract, "tradeMinUSDT"), "tradeMinUSDT") * NOTIONAL_SAFETY
    needed = max(minimum, notional / mark)
    return (needed / step).to_integral_value(rounding=ROUND_CEILING) * step


def stop_price(contract: dict[str, Any], mark: Decimal, distance: Decimal) -> Decimal:
    """A short's stop is above the mark, rounded to the symbol's price precision."""
    places = int(_dec(_field(contract, "pricePrecision"), "pricePrecision"))
    return (mark * (1 + distance)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def refusals(snap: Snapshot, symbol: str, quantity: Decimal, leverage: int) -> list[str]:
    """Every reason a ``--confirm`` run would write nothing."""
    reasons: list[str] = []
    if snap.dual:
        reasons.append(
            "the account is in hedge mode (dualSidePosition true); switch it to one-way in "
            "BingX's interface"
        )
    if _open_positions(snap.positions):
        reasons.append(f"there is already a position on {symbol}")
    if snap.orders:
        reasons.append(f"there is already an open order on {symbol}")
    if not _flag(snap.contract.get("apiStateOpen"), "apiStateOpen"):
        reasons.append(f"{symbol} does not accept openings over the API (apiStateOpen false)")
    if str(snap.contract.get("status")) == NO_NEW_POSITIONS:
        reasons.append(f"{symbol} is in status {NO_NEW_POSITIONS}: no new positions")
    margin = quantity * snap.mark / leverage
    available = _available(snap.wallet)
    if margin > available * MARGIN_SAFETY:
        reasons.append(
            f"the opening needs {margin:.4f} {COIN} of margin, more than 80% of the available "
            f"margin ({available} {COIN})"
        )
    return reasons


def _print_snapshot(snap: Snapshot, symbol: str) -> None:
    contract = snap.contract
    print(f"\n{symbol} in the catalogue:")
    print(
        f"  status={contract.get('status')} apiStateOpen={contract.get('apiStateOpen')} "
        f"quantityPrecision={contract.get('quantityPrecision')} "
        f"pricePrecision={contract.get('pricePrecision')} "
        f"tradeMinQuantity={contract.get('tradeMinQuantity')} "
        f"tradeMinUSDT={contract.get('tradeMinUSDT')}"
    )
    print(f"  mark price: {snap.mark}")
    print(f"\n  dualSidePosition={str(snap.dual).lower()} (one-way is required)")
    print(
        f"  marginType={snap.margin_type}  longLeverage={snap.long_leverage} "
        f"shortLeverage={snap.short_leverage}"
    )
    print(f"  positions on {symbol}: {len(_open_positions(snap.positions))}")
    print(f"  open orders on {symbol}: {len(snap.orders)}")
    print(f"  wallet: {_wallet_line(snap.wallet)}")


def _wallet_line(wallet: dict[str, Any] | None) -> str:
    if wallet is None:
        return f"no {COIN} row"
    return (
        f"balance={wallet.get('balance')} equity={wallet.get('equity')} "
        f"unrealizedProfit={wallet.get('unrealizedProfit', 'n/a')} "
        f"availableMargin={wallet.get('availableMargin')}"
    )


# -- the run ------------------------------------------------------------------------------------


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _why(exc: BaseException) -> str:
    return redact(str(exc)) if isinstance(exc, BingxApiError) else type(exc).__name__


class _Round:
    """One confirmed run: the writes, what is read back, the safety net and the restore."""

    def __init__(
        self,
        venue: WriteVenue,
        snap: Snapshot,
        *,
        symbol: str,
        leverage: int,
        quantity: Decimal,
        stop: Decimal,
        sleep: Callable[[float], Awaitable[None]],
        now_ms: Callable[[], int],
        new_id: Callable[[], str],
    ) -> None:
        self.venue = venue
        self.snap = snap
        self.symbol = symbol
        self.leverage = leverage
        self.quantity = quantity
        self.stop = stop
        self.sleep = sleep
        self.now_ms = now_ms
        self.new_id = new_id
        self.margin_posted = False
        self.leverage_posted = False
        self.opening_sent = False
        # Set once the close is followed by a flat read: from then on an empty position read
        # is a fact, not possibly a read that lags the opening.
        self.flat_after_close = False
        self.opening_id = ""
        self.opening_ts = 0
        self.order_ids: list[str] = []
        self.not_flat = False
        self.problems: list[str] = []

    def problem(self, text: str) -> None:
        self.problems.append(text)
        _err(text)

    async def run(self) -> int:
        try:
            if await self._prepare():
                await self._round_trip()
        except Exception as exc:
            self.problem(f"FAILED: {_why(exc)}")
            if self.opening_sent:
                await self._safety()
        await self._restore()
        return 1 if self.problems else 0

    # -- settings ---------------------------------------------------------------------------

    async def _prepare(self) -> bool:
        symbol, snap = self.symbol, self.snap
        if snap.margin_type != "ISOLATED":
            self.margin_posted = True
            await self.venue.signed(
                "POST", MARGIN_TYPE, {"symbol": symbol, "marginType": "ISOLATED"}
            )
            read = _one(await self.venue.signed("GET", MARGIN_TYPE, {"symbol": symbol}))
            if read.get("marginType") != "ISOLATED":
                self.problem("REFUSING to open: the margin type did not read back as ISOLATED")
                return False
            print("  margin type made ISOLATED and read back")
        if (snap.long_leverage, snap.short_leverage) != (self.leverage, self.leverage):
            self.leverage_posted = True
            await self.venue.signed(
                "POST", LEVERAGE, {"symbol": symbol, "side": "BOTH", "leverage": str(self.leverage)}
            )
            read = _one(await self.venue.signed("GET", LEVERAGE, {"symbol": symbol}))
            got = (read.get("longLeverage"), read.get("shortLeverage"))
            if {str(value) for value in got} != {str(self.leverage)}:
                self.problem(
                    f"REFUSING to open: the leverage did not read back as {self.leverage} "
                    f"(long {got[0]}, short {got[1]})"
                )
                return False
            print(f"  leverage set to {self.leverage} and read back")
        return True

    async def _restore(self) -> None:
        if not (self.margin_posted or self.leverage_posted):
            return
        if self.not_flat:
            self.problem(
                "RESTORE SKIPPED: a position is still open, so the leverage and the margin type "
                "stay as they are"
            )
            return
        snap, symbol = self.snap, self.symbol
        if self.leverage_posted:
            if snap.long_leverage != snap.short_leverage:
                print(
                    f"  long {snap.long_leverage} and short {snap.short_leverage} differed; "
                    f"both are restored to {snap.long_leverage}"
                )
            await self._put_back(
                "leverage",
                LEVERAGE,
                {"symbol": symbol, "side": "BOTH", "leverage": str(snap.long_leverage)},
                lambda row: str(row.get("longLeverage")) == str(snap.long_leverage),
            )
        if self.margin_posted:
            await self._put_back(
                "margin type",
                MARGIN_TYPE,
                {"symbol": symbol, "marginType": snap.margin_type},
                lambda row: row.get("marginType") == snap.margin_type,
            )

    async def _put_back(
        self,
        name: str,
        path: str,
        params: dict[str, str],
        holds: Callable[[dict[str, Any]], bool],
    ) -> None:
        try:
            await self.venue.signed("POST", path, params)
            read = _one(await self.venue.signed("GET", path, {"symbol": self.symbol}))
        except Exception as exc:
            self.problem(
                f"RESTORE FAILED: the {name} was not put back ({_why(exc)}); do it by hand"
            )
            return
        if not holds(read):
            self.problem(f"RESTORE FAILED: the {name} did not read back as found; do it by hand")
            return
        print(f"  {name} put back and read back")

    # -- the round trip ---------------------------------------------------------------------

    async def _round_trip(self) -> None:
        self.opening_id = self.new_id()
        stop_loss = json.dumps(
            {"type": "STOP_MARKET", "stopPrice": float(self.stop), "workingType": "MARK_PRICE"},
            separators=(",", ":"),
        )
        params = {
            "symbol": self.symbol,
            "side": "SELL",
            "positionSide": "BOTH",
            "type": "MARKET",
            "quantity": format(self.quantity, "f"),
            "clientOrderId": self.opening_id,
            "stopLoss": stop_loss,
        }
        print(
            f"\n  OPENING: SELL MARKET {params['quantity']} {self.symbol} with a stop at "
            f"{self.stop} (mark price)"
        )
        self.opening_ts = self.now_ms()
        self.opening_sent = True
        sent = _one(await self.venue.signed("POST", ORDER, params))
        print(f"  acknowledged, order id {_id_len(sent.get('orderId', ''))}")
        await self.sleep(SETTLE_SECONDS)

        opening = await self._read_order("opening", {"clientOrderId": self.opening_id})
        echoed = str(opening.get("clientOrderId", "")) == self.opening_id.lower()
        print(f"  client id echoed lowercased: {'yes' if echoed else 'no'}")
        self.order_ids.append(str(opening.get("orderId") or sent.get("orderId") or ""))

        held = _open_positions(_rows(await self.venue.signed("GET", POSITIONS, self._symbol())))
        if not held:
            raise BingxApiError("no position was found after the opening")
        for row in held:
            amount = _dec(row.get("positionAmt"), "positionAmt")
            print(
                f"  position: positionSide={row.get('positionSide')} amt={_sign(amount)} "
                f"isolated={row.get('isolated')} leverage={row.get('leverage')}"
            )
        resting = _rows(await self.venue.signed("GET", OPEN_ORDERS, self._symbol()))
        self._print_resting(resting)
        wallet = _usdt_row(await self.venue.signed("GET", BALANCE, {}))
        print(f"  wallet now: {_wallet_line(wallet)}")
        self._print_equity(wallet, held)

        quantity = format(
            sum((abs(_dec(r["positionAmt"], "positionAmt")) for r in held), Decimal(0)), "f"
        )
        await self._close(quantity)

    def _symbol(self) -> dict[str, str]:
        return {"symbol": self.symbol}

    async def _read_order(self, label: str, ident: dict[str, str]) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for attempt in range(ORDER_READS):
            row = _one(await self.venue.signed("GET", ORDER, {**self._symbol(), **ident}))
            if str(row.get("status")) in TERMINAL_STATUSES or attempt == ORDER_READS - 1:
                break
            await self.sleep(SETTLE_SECONDS)
        print(
            f"  {label} order: status={row.get('status')} executedQty={row.get('executedQty')} "
            f"avgPrice={row.get('avgPrice')}"
        )
        return row

    def _print_resting(self, resting: list[dict[str, Any]]) -> None:
        if not resting:
            print("  no order rests on the symbol: the stop is NOT in openOrders")
        for row in resting:
            try:
                same = _dec(row.get("stopPrice"), "stopPrice") == self.stop
            except BingxApiError:
                same = False
            verdict = "as sent" if same else f"differs from the {self.stop} sent"
            print(
                f"  resting order: type={row.get('type')} stopPrice={row.get('stopPrice')} "
                f"({verdict}) workingType={row.get('workingType')} client id: "
                f"{'present' if row.get('clientOrderId') else 'absent'} order id "
                f"{_id_len(row.get('orderId', ''))}"
            )

    @staticmethod
    def _print_equity(wallet: dict[str, Any] | None, held: list[dict[str, Any]]) -> None:
        if wallet is None:
            return
        try:
            unrealized = _dec(
                wallet.get("unrealizedProfit", held[0].get("unrealizedProfit")), "pnl"
            )
            expected = _dec(wallet.get("balance"), "balance") + unrealized
            equity = _dec(wallet.get("equity"), "equity")
        except BingxApiError:
            print("  equity vs balance + unrealized PnL: cannot be compared")
            return
        verdict = "yes" if equity == expected else f"no (balance + PnL = {expected})"
        print(f"  equity equals balance + unrealized PnL in {COIN}: {verdict}")

    def _close_params(self, quantity: str, client_id: str) -> dict[str, str]:
        return {
            "symbol": self.symbol,
            "side": "BUY",
            "positionSide": "BOTH",
            "type": "MARKET",
            "quantity": quantity,
            "clientOrderId": client_id,
            "reduceOnly": "true",
        }

    async def _close(self, quantity: str) -> None:
        print("\n  CLOSING: BUY MARKET reduce-only, first with the opening's client order id")
        try:
            sent = _one(
                await self.venue.signed(
                    "POST", ORDER, self._close_params(quantity, self.opening_id)
                )
            )
            print("  BingX does not refuse a reused client order id; that order is the close")
        except BingxApiError as exc:
            print(f"  reused client order id REFUSED: {_why(exc)}")
            print("  sending the close again with a fresh client order id")
            sent = _one(
                await self.venue.signed("POST", ORDER, self._close_params(quantity, self.new_id()))
            )
        await self.sleep(SETTLE_SECONDS)
        close_id = str(sent.get("orderId") or "")
        closed = await self._read_order("close", {"orderId": close_id} if close_id else {})
        self.order_ids.append(str(closed.get("orderId") or close_id))

        raw = await self.venue.signed("GET", POSITIONS, self._symbol())
        rows = _rows(raw)
        if _open_positions(rows):
            raise BingxApiError("the position is not flat after the close")
        amounts = ",".join(str(row.get("positionAmt")) for row in rows)
        shape = f"{len(rows)} row(s), positionAmt={amounts}" if rows else f"{_kind(raw)} of 0 rows"
        print(f"  positions after the close: {shape} (flat)")
        self.flat_after_close = True
        await self._cancel_resting()
        await self._print_fills()

    async def _cancel_resting(self) -> None:
        resting = _rows(await self.venue.signed("GET", OPEN_ORDERS, self._symbol()))
        if not resting:
            print("  no order rests on the symbol after the close")
            return
        print(f"  {len(resting)} order(s) still rest after the close: cancelling")
        for row in resting:
            order_id = row.get("orderId")
            if order_id is None:
                continue
            try:
                await self.venue.signed(
                    "DELETE", ORDER, {**self._symbol(), "orderId": str(order_id)}
                )
            except BingxApiError as exc:
                print(f"  cancel of order {_id_len(order_id)} failed: {_why(exc)}")
        left = _rows(await self.venue.signed("GET", OPEN_ORDERS, self._symbol()))
        if left:
            self.problem(
                f"CANCEL BY HAND: {len(left)} order(s) still rest on {self.symbol} in BingX's "
                "interface"
            )
        else:
            print("  the resting order is gone")

    async def _print_fills(self) -> None:
        start = self.opening_ts - FILL_WINDOW_MS
        end = self.now_ms() + FILL_WINDOW_MS
        for order_id in self.order_ids:
            params = {
                **self._symbol(),
                "tradingUnit": "COIN",
                "startTs": str(start),
                "endTs": str(end),
                "orderId": order_id,
            }
            fills = _rows(await self.venue.signed("GET", FILLS, params))
            if not fills:
                print(f"  no fill read for order {_id_len(order_id)}")
            for fill in fills:
                print(_fill_line(fill))

    # -- the safety net ---------------------------------------------------------------------

    async def _held(self) -> list[dict[str, Any]]:
        return _open_positions(_rows(await self.venue.signed("GET", POSITIONS, self._symbol())))

    async def _opening_executed(self) -> bool | None:
        """Whether the opening filled, at least in part: True, False when it ended unfilled, or
        None when its own record cannot say (a lookup miss can lag the write too)."""
        await self.sleep(SETTLE_SECONDS)
        try:
            row = _one(
                await self.venue.signed(
                    "GET", ORDER, {**self._symbol(), "clientOrderId": self.opening_id}
                )
            )
            executed = _dec(row.get("executedQty"), "executedQty")
        except Exception as exc:
            print(f"  the opening cannot be looked up: {_why(exc)}")
            return None
        status = str(row.get("status"))
        print(f"  opening order: status={status} executedQty={row.get('executedQty')}")
        if executed > 0:
            return True
        return False if status in {"CANCELLED", "FAILED"} else None

    async def _safety(self) -> None:
        """After an opening was sent: find the position, close it reduce-only, and remove a stop
        that still rests. Never opens anything.

        An empty position read is believed only once the close has read flat, or when the
        opening's own record says it never filled. Otherwise the position may simply not be
        visible yet, and its stop is the only protection it has: the stop stays, nothing is put
        back, and the run says CLOSE BY HAND."""
        print("\n  SAFETY: reading the position")
        try:
            rows = await self._held()
            if not rows and not self.flat_after_close:
                executed = await self._opening_executed()
                if executed is not False:
                    for _ in range(ORDER_READS):
                        await self.sleep(SETTLE_SECONDS)
                        rows = await self._held()
                        if rows:
                            break
                    if not rows:
                        self.not_flat = True
                        filled = "filled" if executed else "may have filled"
                        self.problem(
                            f"CLOSE BY HAND: the opening {filled}, but no position on "
                            f"{self.symbol} reads yet. Check it in BingX's interface; its stop "
                            "was left in place."
                        )
                        return
            if rows:
                total = sum((abs(_dec(r["positionAmt"], "positionAmt")) for r in rows), Decimal(0))
                print("  a position exists: sending a reduce-only close")
                try:
                    await self.venue.signed(
                        "POST", ORDER, self._close_params(format(total, "f"), self.new_id())
                    )
                except Exception as exc:
                    print(f"  the close failed: {_why(exc)}")
                await self.sleep(SETTLE_SECONDS)
                rows = await self._held()
        except Exception as exc:
            self.not_flat = True
            self.problem(
                f"CLOSE BY HAND: the position on {self.symbol} could not be confirmed flat "
                f"({_why(exc)})"
            )
            return
        if rows:
            self.not_flat = True
            self.problem(f"CLOSE BY HAND: a position on {self.symbol} is still open")
            return
        print("  the position is flat")
        try:
            await self._cancel_resting()
        except Exception as exc:
            self.problem(f"CANCEL BY HAND: resting orders could not be checked ({_why(exc)})")


async def _fills_only(
    venue: WriteVenue, symbol: str, minutes: int, *, confirm: bool, now_ms: Callable[[], int]
) -> int:
    """``--fills``: one GET of the symbol's fills over the last ``minutes``, printed as BingX
    names them. Nothing else is read and nothing is written."""
    if confirm:
        _err("REFUSING: --fills reads only; it cannot be combined with --confirm.")
        return 1
    if not 1 <= minutes <= MAX_FILL_MINUTES:
        _err(f"REFUSING: the fills window must be between 1 and {MAX_FILL_MINUTES} minutes.")
        return 1
    end = now_ms()
    params = {
        "symbol": symbol,
        "tradingUnit": "COIN",
        "startTs": str(end - minutes * 60_000),
        "endTs": str(end),
    }
    try:
        fills = _rows(await venue.signed("GET", FILLS, params))
    except BingxApiError as exc:
        _err(f"READ FAILED: {_why(exc)}. Nothing was written.")
        return 1
    print(f"{len(fills)} fill(s) on {symbol} in the last {minutes} minutes")
    for fill in fills:
        print(_fill_line(fill))
    return 0


async def run_write_probe(
    venue: WriteVenue,
    *,
    symbol: str,
    leverage: int,
    distance: Decimal,
    confirm: bool,
    ipv6_check: Callable[[], Awaitable[str]],
    sleep: Callable[[float], Awaitable[None]],
    now_ms: Callable[[], int],
    new_id: Callable[[], str],
    fills_minutes: int | None = None,
) -> int:
    """Previews, or with ``confirm`` runs the round trip. Returns the exit code."""
    refusal = args_refusal(symbol, leverage, distance)
    if refusal is not None:
        _err(f"REFUSING: {refusal}. Nothing was read or sent.")
        return 1
    if fills_minutes is not None:
        return await _fills_only(venue, symbol, fills_minutes, confirm=confirm, now_ms=now_ms)
    try:
        route = await ipv6_check()
    except Exception as exc:
        route = f"connect failed: {type(exc).__name__}"
    print(f"IPv6 route to BingX: {route}")
    try:
        snap = await _read_snapshot(venue, symbol)
        quantity = order_quantity(snap.contract, snap.mark)
        stop = stop_price(snap.contract, snap.mark, distance)
        reasons = refusals(snap, symbol, quantity, leverage)
    except BingxApiError as exc:
        _err(f"READ FAILED: {_why(exc)}. Nothing was written.")
        return 1
    _print_snapshot(snap, symbol)
    print(
        f"\n  the opening would be SELL MARKET {format(quantity, 'f')} {symbol} at {leverage}x, "
        f"stop at {stop} ({distance} above the mark)"
    )
    if not confirm:
        for reason in reasons:
            print(f"  a --confirm run would refuse: {reason}")
        print("\nPREVIEW ONLY. Nothing was written. Re-run with --confirm to open and close it.")
        return 0
    if reasons:
        for reason in reasons:
            _err(f"REFUSING: {reason}. Nothing was written.")
        return 1
    run = _Round(
        venue,
        snap,
        symbol=symbol,
        leverage=leverage,
        quantity=quantity,
        stop=stop,
        sleep=sleep,
        now_ms=now_ms,
        new_id=new_id,
    )
    code = await run.run()
    print("\nDONE." if code == 0 else "\nENDED WITH PROBLEMS: see the messages above.")
    return code


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL)
    parser.add_argument("--leverage", type=int, default=DEFAULT_LEVERAGE)
    parser.add_argument("--distance", type=Decimal, default=DEFAULT_DISTANCE)
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="actually open and close a position. Without it this only previews.",
    )
    parser.add_argument(
        "--fills",
        action="store_true",
        help="only read the symbol's fills over the last --minutes, as BingX names their fields",
    )
    parser.add_argument("--minutes", type=int, default=DEFAULT_FILL_MINUTES)
    add_user_email_argument(parser)
    args = parser.parse_args()

    refusal = args_refusal(args.symbol, args.leverage, args.distance)
    if refusal is not None:
        _err(f"REFUSING: {refusal}. Nothing was read or sent.")
        return 1

    settings = get_settings()
    host = urlparse(settings.bingx_base_url).hostname or ""
    print(f"BingX base URL: {settings.bingx_base_url}")
    async with vault_credentials(settings, EXCHANGE, user_email=args.user_email) as vaulted:
        credentials = BingxCredentials(api_key=vaulted.api_key, api_secret=vaulted.api_secret)
        announce(vaulted, f"vault ({EXCHANGE})")
        async with (
            bingx_http_client(
                base_url=settings.bingx_base_url, timeout_seconds=settings.bingx_timeout_seconds
            ) as http,
            signed_transport(settings, credentials) as transport,
        ):

            async def route() -> str:
                return await ipv6_route(host)

            return await run_write_probe(
                LiveBingx(http, transport),
                symbol=args.symbol,
                leverage=args.leverage,
                distance=args.distance,
                confirm=args.confirm,
                ipv6_check=route,
                sleep=asyncio.sleep,
                now_ms=lambda: int(time.time() * 1000),
                new_id=lambda: str(uuid4()),
                fills_minutes=args.minutes if args.fills else None,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
