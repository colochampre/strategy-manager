"""Manual check: a stop that fires on BingX, and how it reads once fired (bingx BX.7).

This is NOT a test. It needs a real API credential (CLAUDE.md rule 1) and, with ``--confirm``,
it TRADES with real money: it opens a long at the smallest size the venue allows (about 2.2 USDT
of notional) with its stop attached just under the mark price, and waits for ordinary volatility
to fire it.

**It previews by default and only trades with ``--confirm``.** The preview sends GETs only.

**Why it exists.** The write probe (BX.5) closed its position by hand, so its stop never fired.
The execution adapter books a fired stop's fills and the venue's documentation has been wrong
more than once in this integration. So this probe records, from a real stop triggered on the
mark price as production sends it:

  - the resting stop's order id, found in ``openOrders`` (it carries no client order id);
  - the stop read by that order id: status, executed quantity and average price, and the raw
    row's field names;
  - whether the fired stop still rests in ``openOrders``;
  - the fills of the stop's order, read by order id, and how many fills the opening produced
    ("one order, N fills" decides whether ``orderId`` plus time is unique);
  - that the position is flat afterwards, and the cost of the whole trip in USDT.

**It changes no setting.** The account must be one-way, the symbol must already be ISOLATED (it
trades at the leverage the symbol holds), and the symbol must hold no position and no open
order, and accept openings over the API, and the margin the opening needs must be within 80% of
the available margin, or nothing is sent.

The stop sits ``--distance`` below the mark (0.15% by default), close enough that ordinary
volatility reaches it within minutes. The position is polled every 10 seconds for up to
``--wait-minutes`` (15 by default); a stop that has not fired by then is left alone, the
position is closed at market (reduce-only), a stop that still rests is cancelled, and the run
ends with STOP DID NOT FIRE and exit code 2.

**An opening is never retried.** If anything fails once the opening was sent, or the run is
interrupted, the position is read and a reduce-only SELL close is sent, then no stop is left
resting. A position that cannot be confirmed flat ends the run with the words CLOSE BY HAND, a
stop that cannot be cancelled with CANCEL BY HAND. An empty position read is not taken as flat
while the opening may have filled (a read can lag the write, CLAUDE.md "a lookup lags the
write"): the opening is looked up by its client order id first.

Nothing printed carries a key, an IP, an account id, an order id, a client order id or a fill id:
ids are printed as their length, and every venue message is redacted.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_bingx_stop.py --user-email <e-mail>              # preview
    uv run python scripts/check_bingx_stop.py --user-email <e-mail> --confirm
    (--symbol, --distance 0.0005..0.02 and --wait-minutes 1..60 are optional)

Exit codes: 0 the stop fired and was read, 1 a refusal or a failure, 2 the stop did not fire.
"""

import argparse
import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, Final
from uuid import uuid4

from check_bingx_write import (
    BALANCE,
    COIN,
    CONTRACTS,
    DEFAULT_SYMBOL,
    FILL_WINDOW_MS,
    MARGIN_SAFETY,
    ORDER,
    ORDER_READS,
    SETTLE_SECONDS,
    SYMBOL_PATTERN,
    LiveBingx,
    WriteVenue,
    order_quantity,
)
from probe_credentials import add_user_email_argument, announce, vault_credentials

from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.bingx import EXCHANGE
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal
from strategy_manager.shared.infrastructure.bingx.factory import signed_transport
from strategy_manager.shared.infrastructure.bingx.http import bingx_http_client
from strategy_manager.shared.infrastructure.bingx.redaction import redact
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    BUY,
    LONG,
    SELL,
    STOP_MARKET,
    BingxFill,
    BingxTradeClient,
)

DEFAULT_DISTANCE: Final = Decimal("0.0015")
MIN_DISTANCE: Final = Decimal("0.0005")
MAX_DISTANCE: Final = Decimal("0.02")
DEFAULT_WAIT_MINUTES: Final = 15
MAX_WAIT_MINUTES: Final = 60
POLL_SECONDS: Final = 10
NOT_FIRED: Final = 2
NOTHING_SENT: Final = "nothing was sent"
# The raw row's values worth printing; every other field is printed by name only, and an id as
# its length.
SHOWN_FIELDS: Final = (
    "status",
    "type",
    "side",
    "executedQty",
    "avgPrice",
    "stopPrice",
    "workingType",
)

Say = Callable[[str], object]
Sleep = Callable[[float], Awaitable[None]]


def _id_len(value: Any) -> str:
    return f"<{len(str(value))} chars>"


def _why(exc: BaseException) -> str:
    return redact(str(exc)) if isinstance(exc, BingxApiError) else type(exc).__name__


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def args_refusal(symbol: str, distance: Decimal, wait_minutes: int) -> str | None:
    """Why an argument typed at the terminal is refused before anything is read, or None."""
    if SYMBOL_PATTERN.match(symbol) is None:
        return f"the symbol must be spelled COIN-USDT, like {DEFAULT_SYMBOL}"
    if not distance.is_finite() or not MIN_DISTANCE <= distance <= MAX_DISTANCE:
        return f"--distance must be between {MIN_DISTANCE} and {MAX_DISTANCE}"
    if not 1 <= wait_minutes <= MAX_WAIT_MINUTES:
        return f"--wait-minutes must be 1 to {MAX_WAIT_MINUTES}, got {wait_minutes}"
    return None


def _wallet_available(data: Any) -> Decimal:
    """``availableMargin`` of the USDT row, from an answer that is a list of rows or an object
    wrapping one. No such row reads as nothing available."""
    if isinstance(data, dict):
        lists = [value for value in data.values() if isinstance(value, list)]
        data = lists[0] if len(lists) == 1 else [data]
    for row in data or []:
        if isinstance(row, dict) and str(row.get("asset", "")).upper() == COIN:
            return Decimal(str(row["availableMargin"]))
    return Decimal(0)


def _catalogue_row(data: Any, symbol: str) -> dict[str, Any]:
    for row in data or []:
        if isinstance(row, dict) and row.get("symbol") == symbol:
            return row
    raise BingxApiError(f"{symbol} is not in the catalogue")


class _Plan:
    def __init__(self, quantity: Decimal, mark: Decimal, stop: str, leverage: Decimal) -> None:
        self.quantity = quantity
        self.mark = mark
        self.stop = stop
        self.leverage = leverage


async def _plan(
    client: Any, raw: WriteVenue, symbol: str, distance: Decimal
) -> tuple[_Plan, list[str]]:
    """Reads every precondition before anything is sent. Returns the plan and the reasons a
    ``--confirm`` run would refuse (none when it can go on)."""
    contract = await client.contract(symbol)
    mark = await client.mark_price(symbol)
    dual = await client.dual_side_position()
    margin_type = await client.margin_type(symbol)
    leverage = (await client.leverage(symbol)).long
    held = await client.positions(symbol)
    resting = await client.open_orders(symbol)
    row = _catalogue_row(await raw.public(CONTRACTS, {}), symbol)
    available = _wallet_available(await raw.signed("GET", BALANCE, {}))
    quantity = order_quantity(row, mark)
    stop = contract.format_price(mark * (1 - distance))

    reasons: list[str] = []
    if dual:
        reasons.append(
            "the account is in hedge mode (dualSidePosition true); switch it to one-way in "
            "BingX's interface"
        )
    if margin_type != "ISOLATED":
        reasons.append(
            f"{symbol} is on {margin_type} margin; this probe changes no setting, so make it "
            "ISOLATED in BingX's interface"
        )
    if held:
        reasons.append(f"there is already a position on {symbol}")
    if resting:
        reasons.append(f"there is already an open order on {symbol}")
    try:
        contract.assert_can_open()
    except BingxRuleRefusal as exc:
        reasons.append(redact(str(exc)))
    if leverage <= 0:
        reasons.append("the symbol's leverage reads as zero")
    else:
        margin = quantity * mark / leverage
        if margin > available * MARGIN_SAFETY:
            reasons.append(
                f"the opening needs {margin:.4f} {COIN} of margin, more than 80% of the "
                f"available margin ({available} {COIN})"
            )
    return _Plan(quantity, mark, stop, leverage), reasons


def _fee_total(fills: list[BingxFill]) -> Decimal:
    return sum((fill.fee for fill in fills), Decimal(0))


class _Trip:
    """One confirmed run: the opening, the wait, what is read back and the safety net."""

    def __init__(  # noqa: PLR0913 -- the run's collaborators, passed through
        self,
        client: Any,
        raw: WriteVenue,
        *,
        symbol: str,
        plan: _Plan,
        wait_minutes: int,
        say: Say,
        sleep: Sleep,
        now_ms: Callable[[], int],
        new_id: Callable[[], str],
    ) -> None:
        self.client = client
        self.raw = raw
        self.symbol = symbol
        self.plan = plan
        self.wait_minutes = wait_minutes
        self.say = say
        self.sleep = sleep
        self.now_ms = now_ms
        self.new_id = new_id
        self.opening_sent = False
        self.opening_cid = ""
        self.opening_id = ""
        self.opening_ts = 0
        # Set once a position was read after the opening: from then on an empty position read
        # is a fact, not possibly a read that lags the opening.
        self.position_seen = False
        self.stop_id = ""
        self.settled = False
        self.not_flat = False
        self.problems: list[str] = []

    def problem(self, text: str) -> None:
        self.problems.append(text)
        self.say(f"PROBLEM: {text}")

    async def run(self) -> int:
        code = 1
        try:
            code = await self._trip()
        except Exception as exc:
            self.problem(f"FAILED: {_why(exc)}")
        finally:
            if self.opening_sent and not self.settled:
                await self._safety()
        if self.problems:
            return 1
        if code == NOT_FIRED:
            self.say("\nSTOP DID NOT FIRE: nothing about a fired stop was learnt; run it again.")
            return NOT_FIRED
        self.say("\nSTOP PROBE DONE")
        return 0

    # -- the trip ---------------------------------------------------------------------------

    async def _trip(self) -> int:
        plan, symbol, client = self.plan, self.symbol, self.client
        self.opening_cid = self.new_id()
        self.say(
            f"\n  OPENING: BUY MARKET {_plain(plan.quantity)} {symbol} with a stop at "
            f"{plan.stop} (mark price)"
        )
        self.opening_ts = self.now_ms()
        self.opening_sent = True
        placed = await client.place_market(
            symbol,
            side=BUY,
            quantity=plan.quantity,
            client_order_id=self.opening_cid,
            reduce_only=False,
            stop_price=plan.stop,
        )
        self.opening_id = placed.order_id
        self.say(f"  acknowledged, order id {_id_len(placed.order_id)}")
        await self.sleep(SETTLE_SECONDS)

        opening = await client.order(symbol, client_order_id=self.opening_cid)
        if opening is None:
            raise BingxApiError("the opening cannot be found by its client order id")
        self.say(
            f"  opening order: status={opening.status} executedQty={opening.executed_quantity} "
            f"avgPrice={opening.average_price}"
        )
        opening_fills = await self._fills(placed.order_id, "the opening")

        held = await client.positions(symbol)
        if not held:
            raise BingxApiError("no position was found after the opening")
        self.position_seen = True
        if any(position.side != LONG for position in held):
            raise BingxApiError("the position read after the opening is not a long")
        quantity = sum((position.amount for position in held), Decimal(0))
        self.say(f"  position: LONG {_plain(quantity)} {symbol}")

        stops = [
            order
            for order in await client.open_orders(symbol)
            if order.type == STOP_MARKET and order.side == SELL
        ]
        if not stops:
            raise BingxApiError("the stop is not resting in openOrders after the opening")
        stop = stops[0]
        self.stop_id = stop.order_id
        self.say(
            f"  resting stop: type={stop.type} stopPrice={stop.stop_price} "
            f"workingType={stop.working_type} client id: "
            f"{'present' if stop.client_order_id else 'absent'} order id "
            f"{_id_len(stop.order_id)}"
        )

        self.say(f"\nwaiting up to {self.wait_minutes} minutes for the stop at {plan.stop} to fire")
        for _ in range(self.wait_minutes * 60 // POLL_SECONDS):
            await self.sleep(POLL_SECONDS)
            held = await client.positions(symbol)
            if not held:
                return await self._fired(opening_fills)
        held = await client.positions(symbol)
        if not held:
            return await self._fired(opening_fills)
        return await self._not_fired(opening_fills, held)

    async def _fired(self, opening_fills: list[BingxFill]) -> int:
        symbol, client = self.symbol, self.client
        self.say("\nthe position went flat: the stop fired")
        self.say("  the position reads flat")
        order = await client.order(symbol, order_id=self.stop_id)
        if order is None:
            self.say("  the stop, read by its order id: not found")
        else:
            self.say(
                f"  the stop, read by its order id: status={order.status} side={order.side} "
                f"executedQty={order.executed_quantity} avgPrice={order.average_price}"
            )
        await self._raw_stop_row()
        if any(row.order_id == self.stop_id for row in await client.open_orders(symbol)):
            self.say("  the stop STILL rests in openOrders after it fired")
            await self._cancel_resting()
        else:
            self.say("  the stop no longer rests in openOrders")
        stop_fills = await self._fills(self.stop_id, "the stop")
        if not stop_fills:
            self.problem("the fired stop produced no fills by its own order id")
            await self._window_fills()
        else:
            self._report_cost(opening_fills, stop_fills)
        self.settled = True
        return 0

    async def _not_fired(self, opening_fills: list[BingxFill], held: list[Any]) -> int:
        symbol, client = self.symbol, self.client
        self.say(f"\nthe stop did not fire in {self.wait_minutes} minutes; closing at market")
        quantity = sum((position.amount for position in held), Decimal(0))
        closing = await client.place_market(
            symbol,
            side=SELL,
            quantity=quantity,
            client_order_id=self.new_id(),
            reduce_only=True,
        )
        await self.sleep(SETTLE_SECONDS)
        order = await client.order(symbol, order_id=closing.order_id)
        if order is not None:
            self.say(
                f"  close order: status={order.status} executedQty={order.executed_quantity} "
                f"avgPrice={order.average_price}"
            )
        close_fills = await self._fills(closing.order_id, "the close")
        await self._confirm_flat()
        await self._cancel_resting()
        if close_fills:
            self._report_cost(opening_fills, close_fills)
        else:
            self.problem("the close produced no fills to read")
        self.settled = True
        return NOT_FIRED

    # -- reading what the venue answers -----------------------------------------------------

    async def _fills(self, order_id: str, label: str) -> list[BingxFill]:
        """The order's fills over a window around the run, read again a few times while none
        shows (a fill can lag its order)."""
        fills: list[BingxFill] = []
        for attempt in range(ORDER_READS):
            fills = await self.client.fills(
                self.symbol,
                order_id,
                start_ms=self.opening_ts - FILL_WINDOW_MS,
                end_ms=self.now_ms() + FILL_WINDOW_MS,
            )
            if fills or attempt == ORDER_READS - 1:
                break
            await self.sleep(SETTLE_SECONDS)
        self.say(f"  {label}: one order, {len(fills)} fill(s)")
        for fill in fills:
            self.say(
                f"    fill: {fill.side} {_plain(fill.quantity)} at {_plain(fill.price)} "
                f"fee {_plain(fill.fee)} {fill.fee_currency}"
            )
        return fills

    async def _window_fills(self) -> None:
        """Every fill on the symbol since just before the opening, each named by whose order it
        is: where a fired stop's fill lands when its own order id finds none."""
        fills = await self.client.fills_in_window(
            self.symbol, start_ms=self.opening_ts - FILL_WINDOW_MS, end_ms=self.now_ms()
        )
        self.say(f"  the symbol's fills since the opening: {len(fills)}")
        for fill in fills:
            if fill.order_id == self.opening_id:
                whose = "the opening's order"
            elif fill.order_id == self.stop_id:
                whose = "the stop's order"
            else:
                whose = f"another order {_id_len(fill.order_id)}"
            self.say(
                f"    fill: {fill.side} {_plain(fill.quantity)} at {_plain(fill.price)} "
                f"fee {_plain(fill.fee)} {fill.fee_currency}, {whose}"
            )

    async def _raw_stop_row(self) -> None:
        """The raw ``GET trade/order`` row of the stop: every field NAME, and the values of the
        few that are not identifiers."""
        data = await self.raw.signed("GET", ORDER, {"symbol": self.symbol, "orderId": self.stop_id})
        row = data.get("order") if isinstance(data, dict) else None
        if not isinstance(row, dict):
            row = data if isinstance(data, dict) else {}
        self.say(f"  raw order fields: {', '.join(sorted(row))}")
        shown = [f"{name}={row[name]}" for name in SHOWN_FIELDS if name in row]
        shown += [
            f"{name}={_id_len(row[name])}" for name in sorted(row) if name.lower().endswith("id")
        ]
        self.say(f"  raw order values: {' '.join(shown)}")

    def _report_cost(self, bought: list[BingxFill], sold: list[BingxFill]) -> None:
        """Fees plus the price move, from the fills, in USDT."""
        fills = bought + sold
        fee_currencies = {fill.fee_currency for fill in fills}
        if fee_currencies != {COIN}:
            self.problem(f"the fees are not all in {COIN}: {sorted(fee_currencies)}")
            return
        bought_qty = sum((f.quantity for f in bought if f.side == BUY), Decimal(0))
        sold_qty = sum((f.quantity for f in sold if f.side == SELL), Decimal(0))
        if bought_qty != sold_qty:
            self.problem(f"the cost cannot be computed: bought {bought_qty}, sold {sold_qty}")
            return
        move = sum((f.price * f.quantity for f in sold), Decimal(0)) - sum(
            (f.price * f.quantity for f in bought), Decimal(0)
        )
        fees = _fee_total(fills)
        self.say(
            f"  cost {_plain(fees - move)} {COIN} (fees {_plain(fees)}, price move {_plain(move)})"
        )

    async def _confirm_flat(self) -> None:
        for attempt in range(ORDER_READS):
            if not await self.client.positions(self.symbol):
                self.say("  the position reads flat")
                return
            if attempt < ORDER_READS - 1:
                await self.sleep(SETTLE_SECONDS)
        self.not_flat = True
        raise BingxApiError("the position is not flat after the close")

    async def _cancel_resting(self) -> None:
        symbol = self.symbol
        resting = await self.client.open_orders(symbol)
        if not resting:
            self.say("  no order rests on the symbol")
            return
        self.say(f"  {len(resting)} order(s) still rest: cancelling")
        for row in resting:
            try:
                await self.raw.signed(
                    "DELETE", ORDER, {"symbol": symbol, "orderId": str(row.order_id)}
                )
            except BingxApiError as exc:
                self.say(f"  cancel of order {_id_len(row.order_id)} failed: {_why(exc)}")
        left = await self.client.open_orders(symbol)
        if left:
            self.problem(
                f"CANCEL BY HAND: {len(left)} order(s) still rest on {symbol} in BingX's interface"
            )
        else:
            self.say("  the resting stop was cancelled")

    # -- the safety net ---------------------------------------------------------------------

    async def _opening_executed(self) -> bool | None:
        """Whether the opening filled, at least in part: True, False when it ended unfilled, or
        None when its own record cannot say (a lookup miss can lag the write too)."""
        await self.sleep(SETTLE_SECONDS)
        try:
            order = await self.client.order(self.symbol, client_order_id=self.opening_cid)
        except Exception as exc:
            self.say(f"  the opening cannot be looked up: {_why(exc)}")
            return None
        if order is None:
            self.say("  the opening cannot be found by its client order id")
            return None
        self.say(f"  opening order: status={order.status} executedQty={order.executed_quantity}")
        if order.executed_quantity > 0:
            return True
        return False if order.status in {"CANCELLED", "FAILED"} else None

    async def _safety(self) -> None:
        """After an opening was sent: find the position, close it reduce-only, and remove a stop
        that still rests. Never opens anything."""
        symbol, client = self.symbol, self.client
        self.say("\n  SAFETY: reading the position")
        try:
            rows = await client.positions(symbol)
            if not rows and not self.position_seen:
                executed = await self._opening_executed()
                if executed is not False:
                    for _ in range(ORDER_READS):
                        await self.sleep(SETTLE_SECONDS)
                        rows = await client.positions(symbol)
                        if rows:
                            break
                    if not rows:
                        self.not_flat = True
                        filled = "filled" if executed else "may have filled"
                        self.problem(
                            f"CLOSE BY HAND: the opening {filled}, but no position on {symbol} "
                            "reads yet. Check it in BingX's interface; its stop was left in "
                            "place."
                        )
                        return
            if rows:
                total = sum((row.amount for row in rows), Decimal(0))
                self.say("  a position exists: sending a reduce-only close")
                try:
                    await client.place_market(
                        symbol,
                        side=SELL,
                        quantity=total,
                        client_order_id=self.new_id(),
                        reduce_only=True,
                    )
                except Exception as exc:
                    self.say(f"  the close failed: {_why(exc)}")
                for attempt in range(ORDER_READS):
                    await self.sleep(SETTLE_SECONDS)
                    rows = await client.positions(symbol)
                    if not rows:
                        break
                    if attempt == ORDER_READS - 1:
                        break
        except Exception as exc:
            self.not_flat = True
            self.problem(
                f"CLOSE BY HAND: the position on {symbol} could not be confirmed flat ({_why(exc)})"
            )
            return
        if rows:
            self.not_flat = True
            self.problem(f"CLOSE BY HAND: a position on {symbol} is still open")
            return
        self.say("  the position is flat")
        try:
            await self._cancel_resting()
        except Exception as exc:
            self.problem(f"CANCEL BY HAND: resting orders could not be checked ({_why(exc)})")


async def run_stop_probe(  # noqa: PLR0913 -- the probe's options, passed through
    client: Any,
    raw: WriteVenue,
    *,
    symbol: str,
    confirm: bool,
    distance: Decimal,
    wait_minutes: int,
    say: Say = print,
    sleep: Sleep = asyncio.sleep,
    now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
    new_id: Callable[[], str] = lambda: str(uuid4()),
) -> int:
    """Previews, or with ``confirm`` opens, waits and reads the stop. Returns the exit code."""
    refusal = args_refusal(symbol, distance, wait_minutes)
    if refusal is not None:
        say(f"REFUSING: {refusal}. {NOTHING_SENT.capitalize()}.")
        return 1
    try:
        plan, reasons = await _plan(client, raw, symbol, distance)
    except BingxApiError as exc:
        say(f"READ FAILED: {_why(exc)}. {NOTHING_SENT.capitalize()}.")
        return 1
    say(
        f"\n  mark {plan.mark}; the opening would be BUY MARKET {_plain(plan.quantity)} {symbol} "
        f"at {_plain(plan.leverage)}x (the leverage the symbol holds), stop at {plan.stop} "
        f"({distance} below the mark)"
    )
    if not confirm:
        for reason in reasons:
            say(f"  a --confirm run would refuse: {reason}")
        say(
            f"\nPREVIEW: would open the long with its stop and wait up to {wait_minutes} "
            f"minutes for it to fire; {NOTHING_SENT}. Add --confirm."
        )
        return 0
    if reasons:
        for reason in reasons:
            say(f"REFUSING: {reason}. {NOTHING_SENT.capitalize()}.")
        return 1
    trip = _Trip(
        client,
        raw,
        symbol=symbol,
        plan=plan,
        wait_minutes=wait_minutes,
        say=say,
        sleep=sleep,
        now_ms=now_ms,
        new_id=new_id,
    )
    return await trip.run()


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL)
    parser.add_argument(
        "--distance",
        type=Decimal,
        default=DEFAULT_DISTANCE,
        help=f"the stop's distance below the mark ({MIN_DISTANCE} to {MAX_DISTANCE})",
    )
    parser.add_argument(
        "--wait-minutes",
        type=int,
        default=DEFAULT_WAIT_MINUTES,
        help=f"how long to wait for the stop to fire (1 to {MAX_WAIT_MINUTES})",
    )
    parser.add_argument("--confirm", action="store_true", help="trade; without it, only GETs")
    add_user_email_argument(parser)
    args = parser.parse_args()

    refusal = args_refusal(args.symbol, args.distance, args.wait_minutes)
    if refusal is not None:
        print(f"REFUSING: {refusal}. Nothing was read or sent.", file=sys.stderr)
        return 1

    settings = get_settings()
    async with vault_credentials(settings, EXCHANGE, user_email=args.user_email) as vaulted:
        credentials = BingxCredentials(api_key=vaulted.api_key, api_secret=vaulted.api_secret)
        announce(vaulted, f"vault ({EXCHANGE})")
        async with (
            bingx_http_client(
                base_url=settings.bingx_base_url, timeout_seconds=settings.bingx_timeout_seconds
            ) as http,
            signed_transport(settings, credentials) as transport,
        ):
            return await run_stop_probe(
                BingxTradeClient(transport),
                LiveBingx(http, transport),
                symbol=args.symbol,
                confirm=args.confirm,
                distance=args.distance,
                wait_minutes=args.wait_minutes,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
