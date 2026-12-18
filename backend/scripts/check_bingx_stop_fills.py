"""Live probe: which order holds a fired BingX stop's fills (bingx BX.7, D4 and D5).

GET-only. Places nothing and changes no setting.

**Why it exists.** BX.7's stop probe fired a real stop. Read by its own order id, the
resting stop was ``FILLED`` with the right quantity, yet no fill was booked under that id:
its one fill sat under another order id, and the stop's row carried a ``triggerOrderId``.
A first run of this check then found a fired stop as two ``STOP_MARKET`` orders, both
``FILLED``: ``allOrders`` lists the one that executed and holds the fill, and its
``triggerOrderId`` names the other, which holds none. The execution adapter reads the
resting stop by its id and its fills by its ``triggerOrderId``, so what must hold is that
the two orders name each other and one of them holds the whole fill.

Over the last ``--hours`` (24 by default, 1 to 167), it reads the symbol's orders
(``trade/allOrders``) and fills (``trade/allFillOrders``). For every ``STOP_MARKET`` order
that ``FILLED``, it prints how many fills it holds against what it executed, the order its
``triggerOrderId`` names (read by that id: type, side, status, ``reduceOnly``) and how many
fills that order holds, whether each names the other, and which of the two holds the whole
fill.

``PASS trigger link`` when, for every fired stop, the two orders name each other and exactly
one of them holds the whole executed quantity; ``FAIL`` when one does not; ``UNSETTLED``
when no stop fired in the window. Ids are never printed, only compared.

Exit code: 0 PASS, 1 FAIL, 2 UNSETTLED.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_bingx_stop_fills.py --user-email <e-mail> [--symbol SOLUSDT]
        [--hours 24]
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from probe_credentials import add_user_email_argument, announce, vault_credentials

from strategy_manager.execution.infrastructure.bingx_futures_exchange import venue_symbol
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.bingx import EXCHANGE
from strategy_manager.shared.infrastructure.bingx.factory import signed_transport
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    ORDER_PATH,
    BingxFill,
    BingxTradeClient,
)

ALL_ORDERS_PATH: Final = "/openApi/swap/v2/trade/allOrders"
ORDERS_LIMIT: Final = "1000"
HOUR_MS: Final = 3_600_000
DEFAULT_HOURS: Final = 24
# The fills read refuses a window over 7 days; an hour less keeps clear of that edge.
MAX_HOURS: Final = 7 * 24 - 1
STOP_MARKET: Final = "STOP_MARKET"
FILLED: Final = "FILLED"

PASS: Final = "PASS"
FAIL: Final = "FAIL"
UNSETTLED: Final = "UNSETTLED"

Say = Callable[[str], None]


def _rows(data: Any, key: str) -> list[dict[str, Any]]:
    """A list answer, or the list under ``key`` of an object answer; dict rows only."""
    rows = data.get(key) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal(0)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _order_id(value: Any) -> str:
    """An order id as text; zero names no order, as an absent ``positionID`` reads."""
    text = "" if value is None or isinstance(value, bool) else str(value).strip()
    return "" if text == "0" else text


def _held(fills: list[BingxFill], order_id: str) -> tuple[int, Decimal]:
    mine = [fill for fill in fills if fill.order_id == order_id]
    return len(mine), sum((fill.quantity for fill in mine), Decimal(0))


async def _check_stop(
    listed: dict[str, Any],
    fills: list[BingxFill],
    order_row: Callable[[str], Awaitable[Any]],
    say: Say,
) -> bool:
    """Prints how one fired stop's two orders link; True when they name each other and
    exactly one of them holds the whole executed quantity, so reading the other by its id
    and following its ``triggerOrderId`` reaches the fills."""
    listed_id = _order_id(listed.get("orderId"))
    trigger = _order_id(listed.get("triggerOrderId"))
    executed = _decimal(listed.get("executedQty"))
    say(
        f"fired stop: side={listed.get('side')} executedQty={executed} "
        f"avgPrice={listed.get('avgPrice')} stopPrice={listed.get('stopPrice')} "
        f"workingType={listed.get('workingType')}"
    )
    count, quantity = _held(fills, listed_id)
    say(f"  this order holds {count} fill(s): {quantity} of the {executed} it executed")
    if not trigger:
        say("  it names no triggerOrderId")
        return False
    try:
        data = await order_row(trigger)
    except Exception as exc:  # noqa: BLE001 -- a probe reports a failed read, it never stops
        say(f"  the order its triggerOrderId names cannot be read: {type(exc).__name__}: {exc}")
        return False
    row = data.get("order") if isinstance(data, dict) else None
    if not isinstance(row, dict):
        row = data if isinstance(data, dict) else {}
    say(
        f"  its triggerOrderId names an order: type={row.get('type')} side={row.get('side')} "
        f"status={row.get('status')} reduceOnly={row.get('reduceOnly')}"
    )
    twin_count, twin_quantity = _held(fills, trigger)
    say(f"  that order holds {twin_count} fill(s): {twin_quantity}")
    for fill in [fill for fill in fills if fill.order_id in (listed_id, trigger)]:
        say(
            f"    fill: {fill.side} {fill.quantity} at {fill.price} fee {fill.fee} "
            f"{fill.fee_currency}"
        )
    mutual = _order_id(row.get("triggerOrderId")) == listed_id
    say(f"  the two orders name each other: {'yes' if mutual else 'no'}")
    if quantity == executed and twin_count == 0:
        holder = "this order"
    elif twin_quantity == executed and count == 0:
        holder = "the order its triggerOrderId names"
    else:
        holder = ""
    say(f"  the whole fill is held by: {holder or 'neither alone'}")
    return mutual and bool(holder) and executed > 0


async def run_link_check(
    *,
    orders: Callable[[int, int], Awaitable[Any]],
    fills: Callable[[int, int], Awaitable[list[BingxFill]]],
    order_row: Callable[[str], Awaitable[Any]],
    now_ms: int,
    hours: int,
    say: Say = print,
) -> int:
    if not 1 <= hours <= MAX_HOURS:
        say(f"REFUSING: --hours must be 1 to {MAX_HOURS}, got {hours}. Nothing was read.")
        return 1
    start_ms = now_ms - hours * HOUR_MS
    stops = [
        row
        for row in _rows(await orders(start_ms, now_ms), "orders")
        if row.get("type") == STOP_MARKET and row.get("status") == FILLED
    ]
    window_fills = await fills(start_ms, now_ms)
    say(f"{len(stops)} fired stop(s) and {len(window_fills)} fill(s) in the last {hours} hours")
    if not stops:
        say(f"{UNSETTLED} trigger link: no stop fired in the window")
        return 2
    linked = [await _check_stop(stop, window_fills, order_row, say) for stop in stops]
    if all(linked):
        say(
            f"{PASS} trigger link: every fired stop's two orders name each other and one "
            "holds the whole fill"
        )
        return 0
    say(f"{FAIL} trigger link: {linked.count(False)} fired stop(s) not linked that way")
    return 1


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_user_email_argument(parser)
    parser.add_argument("--symbol", default="SOLUSDT", help="the market the stop fired on")
    parser.add_argument(
        "--hours",
        type=int,
        default=DEFAULT_HOURS,
        help=f"how far back to read (1 to {MAX_HOURS})",
    )
    args = parser.parse_args()
    pair = venue_symbol(args.symbol)

    settings = get_settings()
    async with vault_credentials(settings, EXCHANGE, user_email=args.user_email) as vaulted:
        credentials = BingxCredentials(api_key=vaulted.api_key, api_secret=vaulted.api_secret)
        announce(vaulted, f"vault ({EXCHANGE})")
        async with signed_transport(settings, credentials) as signed:
            client = BingxTradeClient(signed)

            async def orders(start_ms: int, end_ms: int) -> Any:
                return await signed.get(
                    ALL_ORDERS_PATH,
                    {
                        "symbol": pair,
                        "startTime": str(start_ms),
                        "endTime": str(end_ms),
                        "limit": ORDERS_LIMIT,
                    },
                )

            async def fills(start_ms: int, end_ms: int) -> list[BingxFill]:
                return await client.fills_in_window(pair, start_ms=start_ms, end_ms=end_ms)

            async def order_row(order_id: str) -> Any:
                return await signed.get(ORDER_PATH, {"symbol": pair, "orderId": order_id})

            return await run_link_check(
                orders=orders,
                fills=fills,
                order_row=order_row,
                now_ms=int(datetime.now(UTC).timestamp() * 1000),
                hours=args.hours,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
