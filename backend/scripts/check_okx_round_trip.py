"""Manual check: one real round trip on OKX at the smallest size, with its cost (okx OKX.6).

This is NOT a test. It needs a real API credential (CLAUDE.md rule 1) and, with ``--confirm``,
it TRADES with real money: it opens a long on a perpetual at the instrument's smallest size
(``minSz`` contracts, about 0.57 USDT of SOL), with a stop attached, and closes it at once.

**It previews by default and only trades with ``--confirm``.** The preview sends GETs only.

**Why it exists.** No execution adapter exists for OKX yet (OKX.3b), so this probe sends the
orders itself, the way the adapter is expected to, and records what only a real position shows:

  - a market opening in contracts, isolated, with the stop attached to it
    (``attachAlgoOrds``: a market stop on the mark price), and how that stop then rests;
  - the opening and its fills, read back by the client order id: price, size, fee and the
    fee's currency;
  - the trading account's availability while an isolated position holds margin;
  - a reduce-only market close of the whole position, its fills, and whether the attached
    stop is gone once the position is flat;
  - the cost: both fees plus the price move, beside what the balance itself moved.

The account must be in futures mode and one-way and hold nothing on the instrument; the size
must be whole lots, at least ``minSz`` and at most 2 USDT of notional; and the stop must sit
before liquidation at the leverage the instrument already holds, which is never changed. Whatever
fails after the opening, the position is closed and, once it is flat, every stop left on the
instrument is cancelled. A position still open at the end fails the run with CLOSE BY HAND.

Prints the venue's answers with every id replaced by its length and every message redacted.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_okx_round_trip.py --user-email <e-mail>              # preview
    uv run python scripts/check_okx_round_trip.py --user-email <e-mail> --confirm
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal
from typing import Any, Final, NamedTuple

from check_okx_write import (
    Answer,
    HttpRawOkx,
    RawOkx,
    accepted,
    account_refusal,
    client_order_id,
    first,
    sanitize,
    stop_trigger,
    what_is_held,
)
from probe_credentials import add_user_email_argument, vault_okx_credentials

from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.redaction import redact
from strategy_manager.shared.infrastructure.okx.signer import OkxSigner

DEFAULT_INST: Final = "SOL-USDT-SWAP"
DEFAULT_DISTANCE: Final = Decimal("0.10")
MIN_DISTANCE: Final = Decimal("0.05")
MAX_DISTANCE: Final = Decimal("0.30")
MAX_NOTIONAL: Final = Decimal("2")
FILL_READS: Final = 5
FILL_PAUSE_SECONDS: Final = 1.0
NOTHING_SENT: Final = "nothing was sent"
ORDER: Final = "/api/v5/trade/order"
STOP_TYPES: Final = ("conditional", "oco")

Sleep = Callable[[float], Awaitable[None]]


class Fill(NamedTuple):
    side: str
    price: Decimal
    size: Decimal
    fee: Decimal
    fee_ccy: str


def round_trip_cost(fills: list[Fill], *, ct_val: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """Fees (negative is a charge), the price move, and the cost (positive is a loss).

    Sizes are contracts, so the move is priced through the contract value.
    """
    fees = sum((fill.fee for fill in fills), Decimal(0))
    move = sum(
        (fill.price * fill.size * ct_val * (1 if fill.side == "sell" else -1) for fill in fills),
        Decimal(0),
    )
    return fees, move, -(fees + move)


def stop_refusal(leverage: int, distance: Decimal) -> str | None:
    """Why a stop this far is past liquidation at this leverage, or None.

    The rule the strategies follow: leverage * (stop% + 1) may not pass 100.
    """
    if leverage * (distance * 100 + 1) > 100:
        return f"a stop {distance:%} away is past liquidation at {leverage}x"
    return None


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _fill(row: Mapping[str, Any]) -> Fill:
    return Fill(
        side=str(row.get("side")),
        price=Decimal(str(row.get("fillPx"))),
        size=Decimal(str(row.get("fillSz"))),
        fee=Decimal(str(row.get("fee") or "0")),
        fee_ccy=str(row.get("feeCcy")),
    )


async def run_round_trip(  # noqa: PLR0911, PLR0912, PLR0913, PLR0915 -- a linear script
    okx: RawOkx,
    *,
    inst: str,
    confirm: bool,
    contracts: Decimal | None,
    distance: Decimal,
    say: Callable[[str], object] = print,
    sleep: Sleep = asyncio.sleep,
) -> int:
    def show(title: str, answer: Answer) -> None:
        say(f"\n== {title}: HTTP {answer.status} code={answer.code} msg={redact(answer.msg)!r}")
        say(json.dumps(sanitize(answer.data), indent=2, sort_keys=True))

    def refuse(reason: str) -> int:
        say(f"\nREFUSED: {reason}; {NOTHING_SENT}.")
        return 1

    if not MIN_DISTANCE <= distance <= MAX_DISTANCE:
        return refuse(f"--distance must be {MIN_DISTANCE} to {MAX_DISTANCE}, got {distance}")

    config = await okx.get("/api/v5/account/config")
    if not accepted(config):
        show("account/config", config)
        return refuse("the account configuration could not be read")
    modes = first(config)
    say(
        f"account: acctLv={modes.get('acctLv')} posMode={modes.get('posMode')}"
        f" perm={modes.get('perm')}"
    )
    reason = account_refusal(modes)
    if reason is not None:
        return refuse(reason)

    instrument = first(
        await okx.get("/api/v5/public/instruments", {"instType": "SWAP", "instId": inst})
    )
    mark_row = first(
        await okx.get("/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst})
    )
    if instrument.get("state") != "live" or not mark_row.get("markPx"):
        return refuse(f"{inst} is not a live perpetual with a mark price")
    min_size = Decimal(str(instrument["minSz"]))
    lot = Decimal(str(instrument["lotSz"]))
    ct_val = Decimal(str(instrument["ctVal"]))
    tick = Decimal(str(instrument["tickSz"]))
    mark = Decimal(str(mark_row["markPx"]))
    say(f"{inst}: minSz={min_size} lotSz={lot} ctVal={ct_val} tickSz={tick} mark={mark}")

    held = await what_is_held(okx, inst, after_writes=False)
    if held:
        return refuse("; ".join(held))

    lever_info = await okx.get(
        "/api/v5/account/leverage-info", {"instId": inst, "mgnMode": "isolated"}
    )
    show("leverage-info, isolated", lever_info)
    try:
        leverage = int(Decimal(str(first(lever_info).get("lever"))))
    except ArithmeticError:
        return refuse("the leverage the instrument holds could not be read")
    reason = stop_refusal(leverage, distance)
    if reason is not None:
        return refuse(reason)

    size = contracts if contracts is not None else min_size
    if size < min_size or size % lot != 0:
        return refuse(f"{size} contracts is not whole lots of {lot} from {min_size}")
    notional = size * ct_val * mark
    if notional > MAX_NOTIONAL:
        return refuse(f"the notional {_plain(notional)} USDT is above {MAX_NOTIONAL} USDT")
    trigger = stop_trigger(mark, distance, tick)
    say(
        f"size: {size} contracts = {_plain(size * ct_val)} of the coin,"
        f" notional {_plain(notional)} USDT, margin about {_plain(notional / leverage)} USDT"
        f" at {leverage}x; the stop at {trigger} ({distance:%} below the mark)"
    )

    show("trading balance USDT, before", await okx.get("/api/v5/account/balance", {"ccy": "USDT"}))
    show(
        "trade fee",
        await okx.get("/api/v5/account/trade-fee", {"instType": "SWAP", "instFamily": inst[:-5]}),
    )

    if not confirm:
        say(
            f"\nPREVIEW: would open {size} contracts long on {inst} with a stop at {trigger}"
            f" and close them at once; {NOTHING_SENT}. Add --confirm."
        )
        return 0

    async def fills_of(order_id: str, title: str) -> list[Fill]:
        for _ in range(FILL_READS):
            answer = await okx.get(
                "/api/v5/trade/fills", {"instType": "SWAP", "instId": inst, "ordId": order_id}
            )
            if accepted(answer) and answer.data:
                show(title, answer)
                return [_fill(row) for row in answer.data]
            await sleep(FILL_PAUSE_SECONDS)
        show(f"{title}, none after {FILL_READS} reads", answer)
        return []

    async def resting_stops() -> list[Mapping[str, Any]]:
        rows: list[Mapping[str, Any]] = []
        for kind in STOP_TYPES:
            answer = await okx.get(
                "/api/v5/trade/orders-algo-pending", {"ordType": kind, "instId": inst}
            )
            show(f"pending {kind} orders", answer)
            rows.extend(answer.data)
        return rows

    async def position() -> Decimal:
        answer = await okx.get("/api/v5/account/positions", {"instType": "SWAP", "instId": inst})
        show("position", answer)
        if not accepted(answer):
            raise RuntimeError(f"the position could not be read (code {answer.code})")
        return sum((Decimal(str(row.get("pos") or "0")) for row in answer.data), Decimal(0))

    async def close(contracts_held: Decimal, title: str) -> Answer:
        answer = await okx.post(
            ORDER,
            {
                "instId": inst,
                "tdMode": "isolated",
                "side": "sell" if contracts_held > 0 else "buy",
                "ordType": "market",
                "sz": str(abs(contracts_held)),
                "reduceOnly": True,
                "clOrdId": client_order_id(),
            },
        )
        show(title, answer)
        return answer

    failures: list[str] = []
    try:
        own, stop_id = client_order_id(), client_order_id()
        opening = await okx.post(
            ORDER,
            {
                "instId": inst,
                "tdMode": "isolated",
                "side": "buy",
                "ordType": "market",
                "sz": str(size),
                "clOrdId": own,
                "attachAlgoOrds": [
                    {
                        "attachAlgoClOrdId": stop_id,
                        "slTriggerPx": str(trigger),
                        "slOrdPx": "-1",
                        "slTriggerPxType": "mark",
                    }
                ],
            },
        )
        show("open, market buy with the stop attached", opening)
        if not accepted(opening):
            failures.append("the opening was refused")
            return 1
        show(
            "the opening, read by its clOrdId",
            await okx.get(ORDER, {"instId": inst, "clOrdId": own}),
        )
        open_fills = await fills_of(str(first(opening).get("ordId")), "the opening's fills")

        held_contracts = await position()
        show(
            "trading balance USDT, with the position open",
            await okx.get("/api/v5/account/balance", {"ccy": "USDT"}),
        )
        await resting_stops()
        show(
            "the attached stop, read by its attachAlgoClOrdId",
            await okx.get("/api/v5/trade/order-algo", {"algoClOrdId": stop_id}),
        )

        closing = await close(held_contracts or size, "close, market sell reduce-only")
        if not accepted(closing):
            failures.append("the close was refused")
            return 1
        close_fills = await fills_of(str(first(closing).get("ordId")), "the close's fills")

        rests = any(row.get("algoClOrdId") == stop_id for row in await resting_stops())
        say(
            "\nthe attached stop still rested after the close; it is cancelled below"
            if rests
            else "\nthe attached stop was gone after the close"
        )
        show(
            "trading balance USDT, after",
            await okx.get("/api/v5/account/balance", {"ccy": "USDT"}),
        )
        for fill in open_fills + close_fills:
            say(f"fill: {fill.side} {fill.size} at {fill.price}, fee {fill.fee} {fill.fee_ccy}")
        # A cost from one leg alone would be made up, so none is printed.
        legs = (("opening", open_fills), ("close", close_fills))
        missing = [leg for leg, read in legs if not read]
        if missing:
            failures.append(f"no fills were read for the {' and the '.join(missing)}")
        else:
            fees, move, cost = round_trip_cost(open_fills + close_fills, ct_val=ct_val)
            say(f"fees {_plain(fees)} + price move {_plain(move)}: cost {_plain(cost)} USDT")
    finally:

        async def flatten() -> None:
            open_contracts = await position()
            if open_contracts != 0:
                await close(open_contracts, "cleanup: close what is still open")

        async def cancel_left() -> None:
            # Never while a position is open: its stop is what protects it.
            if await position() != 0:
                return
            left = await resting_stops()
            if left:
                show(
                    "cleanup: cancel the stops left",
                    await okx.post(
                        "/api/v5/trade/cancel-algos",
                        [{"instId": inst, "algoId": row.get("algoId")} for row in left],
                    ),
                )

        async def nothing_held() -> None:
            failures.extend(await what_is_held(okx, inst, after_writes=True))

        for step, action in (
            ("closing what is open", flatten),
            ("cancelling the stops left", cancel_left),
            ("checking the instrument", nothing_held),
        ):
            try:
                await action()
            except Exception as exc:  # noqa: BLE001 -- recorded; the next step still runs
                failures.append(f"{step} raised {type(exc).__name__}")
        for failure in failures:
            say(f"\nFAILED: {failure}.")
        if failures:
            say(
                f"CLOSE BY HAND in OKX's app: any position on {inst}, then every conditional"
                " order left on it."
            )

    if failures:
        return 1
    say("\nROUND TRIP DONE")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_user_email_argument(parser)
    parser.add_argument(
        "--inst", default=DEFAULT_INST, help="the perpetual, OKX's spelling (SOL-USDT-SWAP)"
    )
    parser.add_argument(
        "--contracts", type=Decimal, default=None, help="the size in contracts (default: minSz)"
    )
    parser.add_argument(
        "--distance",
        type=Decimal,
        default=DEFAULT_DISTANCE,
        help=f"the stop's distance below the mark ({MIN_DISTANCE} to {MAX_DISTANCE})",
    )
    parser.add_argument("--confirm", action="store_true", help="trade; without it, only GETs")
    args = parser.parse_args()

    settings = get_settings()
    async with vault_okx_credentials(settings, user_email=args.user_email) as credentials:
        print(f"Signing as ***{credentials.api_key[-4:]}  (from the vault)")
        signer = OkxSigner(credentials, SystemClock())
        async with okx_http_client(
            base_url=settings.okx_base_url, timeout_seconds=settings.okx_timeout_seconds
        ) as http:
            return await run_round_trip(
                HttpRawOkx(http, signer),
                inst=args.inst,
                confirm=args.confirm,
                contracts=args.contracts,
                distance=args.distance,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
