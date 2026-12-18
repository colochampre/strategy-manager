"""Live probe: which order holds a fired BingX stop's fills (bingx BX.7, D4 and D5).

GET-only. Places nothing and changes no setting.

**Why it exists.** BX.7's stop probe fired a real stop. Read by its own order id, the
resting stop was ``FILLED`` with the right quantity, yet no fill was booked under that id.
Two runs of this check then showed the shape. A fired stop is two ``STOP_MARKET`` orders,
both ``FILLED``. The resting stop, the one the execution adapter records, holds no fill, and
its own ``triggerOrderId`` names ANOTHER order. The order it created holds the fill and names
the resting stop as ITS ``triggerOrderId``, and ``allOrders`` lists that one. The adapter's
``read_stop`` finds the created order by that link, so this check verifies exactly that.

Over the last ``--hours`` (24 by default, 1 to 167), it reads the symbol's orders
(``trade/allOrders``) and fills (``trade/allFillOrders``). Each fired stop is found from the
listed ``STOP_MARKET`` orders that ``FILLED``: one holding fills stands for the resting stop
its ``triggerOrderId`` names, and one holding none is the resting stop itself. For each, the
check reads the resting stop by its id and prints:

  - how many fills its own order id holds;
  - what its own ``triggerOrderId`` names (type, side, status, and the fills it holds);
  - how many listed orders name it as their ``triggerOrderId``;
  - how many fills that order holds, against what the stop executed.

``PASS created order`` when, for every fired stop, exactly one listed order names it and holds
its whole executed quantity, while the stop holds none itself. ``FAIL`` when one does not;
``UNSETTLED`` when no stop fired in the window. Ids are never printed, only compared.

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
    ALL_ORDERS_PATH,
    ORDER_PATH,
    ORDERS_WINDOW_LIMIT,
    BingxFill,
    BingxTradeClient,
)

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
OrderRow = Callable[[str], Awaitable[Any]]


def _rows(data: Any, key: str) -> list[dict[str, Any]]:
    """A list answer, or the list under ``key`` of an object answer; dict rows only."""
    rows = data.get(key) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _unwrap(data: Any) -> dict[str, Any]:
    row = data.get("order") if isinstance(data, dict) else None
    if isinstance(row, dict):
        return row
    return data if isinstance(data, dict) else {}


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal(0)


def _order_id(value: Any) -> str:
    """An order id as text; zero names no order, as an absent ``positionID`` reads."""
    text = "" if value is None or isinstance(value, bool) else str(value).strip()
    return "" if text == "0" else text


def _held(fills: list[BingxFill], order_id: str) -> tuple[int, Decimal]:
    mine = [fill for fill in fills if fill.order_id == order_id]
    return len(mine), sum((fill.quantity for fill in mine), Decimal(0))


async def _describe_own_trigger(
    stop: dict[str, Any],
    listed: list[dict[str, Any]],
    fills: list[BingxFill],
    order_row: OrderRow,
) -> str:
    """What the resting stop's OWN ``triggerOrderId`` names: recorded, never followed."""
    trigger = _order_id(stop.get("triggerOrderId"))
    if not trigger:
        return "no order"
    row = next((row for row in listed if _order_id(row.get("orderId")) == trigger), None)
    if row is None:
        try:
            row = _unwrap(await order_row(trigger))
        except Exception as exc:  # noqa: BLE001 -- a probe reports a failed read, it never stops
            return f"an order that cannot be read ({type(exc).__name__})"
    count, _ = _held(fills, trigger)
    return f"{row.get('type')} {row.get('side')} {row.get('status')}, holding {count} fill(s)"


async def _check_resting(
    stop_id: str,
    listed: list[dict[str, Any]],
    fills: list[BingxFill],
    order_row: OrderRow,
    say: Say,
) -> bool:
    """True when exactly one listed order names the stop and holds its whole fill."""
    try:
        stop = _unwrap(await order_row(stop_id))
    except Exception as exc:  # noqa: BLE001 -- a probe reports a failed read, it never stops
        say(f"fired stop: the resting stop cannot be read: {type(exc).__name__}: {exc}")
        return False
    executed = _decimal(stop.get("executedQty"))
    say(
        f"fired stop: type={stop.get('type')} side={stop.get('side')} "
        f"status={stop.get('status')} executedQty={executed} avgPrice={stop.get('avgPrice')} "
        f"stopPrice={stop.get('stopPrice')} workingType={stop.get('workingType')}"
    )
    own_count, _ = _held(fills, stop_id)
    say(f"  its own order id holds {own_count} fill(s)")
    described = await _describe_own_trigger(stop, listed, fills, order_row)
    say(f"  its own triggerOrderId names: {described}")
    created = [row for row in listed if _order_id(row.get("triggerOrderId")) == stop_id]
    say(f"  orders naming it as their trigger: {len(created)}")
    if len(created) != 1:
        return False
    created_id = _order_id(created[0].get("orderId"))
    count, quantity = _held(fills, created_id)
    say(
        f"  that order holds {count} fill(s): {quantity} of the {executed} the stop executed "
        f"(type={created[0].get('type')} side={created[0].get('side')})"
    )
    for fill in [fill for fill in fills if fill.order_id == created_id]:
        say(
            f"    fill: {fill.side} {fill.quantity} at {fill.price} fee {fill.fee} "
            f"{fill.fee_currency}"
        )
    # The adapter starts from a resting STOP_MARKET (the one ``openOrders`` listed), never
    # from another kind of order a filled one happens to name.
    is_stop = stop.get("type") == STOP_MARKET
    if not is_stop:
        say("  what it names is not a STOP_MARKET, so it is no resting stop")
    return is_stop and own_count == 0 and count > 0 and quantity == executed and executed > 0


async def run_link_check(
    *,
    orders: Callable[[int, int], Awaitable[Any]],
    fills: Callable[[int, int], Awaitable[list[BingxFill]]],
    order_row: OrderRow,
    now_ms: int,
    hours: int,
    say: Say = print,
) -> int:
    if not 1 <= hours <= MAX_HOURS:
        say(f"REFUSING: --hours must be 1 to {MAX_HOURS}, got {hours}. Nothing was read.")
        return 1
    start_ms = now_ms - hours * HOUR_MS
    listed = _rows(await orders(start_ms, now_ms), "orders")
    window_fills = await fills(start_ms, now_ms)

    resting: list[str] = []
    unlinked = 0
    for row in listed:
        if row.get("type") != STOP_MARKET or row.get("status") != FILLED:
            continue
        stop_id = _order_id(row.get("orderId"))
        count, _ = _held(window_fills, stop_id)
        if count:
            # It holds fills, so it is the order a stop created: the stop is what it names.
            stop_id = _order_id(row.get("triggerOrderId"))
            if not stop_id:
                say("a fired STOP_MARKET order holds fills but names no triggerOrderId")
                unlinked += 1
                continue
        if stop_id not in resting:
            resting.append(stop_id)

    say(f"{len(resting)} fired stop(s) and {len(window_fills)} fill(s) in the last {hours} hours")
    if not resting and not unlinked:
        say(f"{UNSETTLED} created order: no stop fired in the window")
        return 2
    checked = [
        await _check_resting(stop_id, listed, window_fills, order_row, say) for stop_id in resting
    ]
    failed = unlinked + checked.count(False)
    if failed == 0:
        say(
            f"{PASS} created order: every fired stop is named by exactly one order, which "
            "holds its whole fill"
        )
        return 0
    say(f"{FAIL} created order: {failed} fired stop(s) not found that way")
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
                        "limit": str(ORDERS_WINDOW_LIMIT),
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
