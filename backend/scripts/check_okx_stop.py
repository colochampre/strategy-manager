"""Manual check: a stop that fires on OKX, and how it reads once fired (okx OKX.6b).

This is NOT a test. It needs a real API credential (CLAUDE.md rule 1) and, with ``--confirm``,
it TRADES with real money: it opens a long at the instrument's smallest size (``minSz``
contracts, about 0.57 USDT of SOL) with its stop attached just under the mark price, and waits
for ordinary volatility to fire it.

**It previews by default and only trades with ``--confirm``.** The preview sends GETs only.

**Why it exists.** The round trip (OKX.6) closed its position by hand, so its stop never fired.
The stop watcher of the execution adapter (OKX.3b) books a fired stop's fills, and the venue's
documentation has been wrong twice in this integration. So this probe records, from a real
stop triggered on the mark price as production will send it:

  - the conditional order once triggered (``orders-algo-history``): its state, the size and
    price it reports, and the order ids it names (``ordIdList``);
  - the fills of the order it placed, read by that order id: price, fee and fee currency, and
    whether the fill says it closed (``subType``);
  - that the position is flat afterwards, and the cost of the whole trip.

The stop sits ``--distance`` below the mark (0.15% by default), close enough that ordinary
volatility reaches it within minutes. The position is polled every 10 seconds for up to
``--wait-minutes`` (15 by default); a stop that has not fired by then is left alone, the
position is closed at market, and the run ends with STOP DID NOT FIRE and exit code 2. The same
guards and cleanup as the round trip apply (``Trader`` in ``check_okx_round_trip.py``).

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_okx_stop.py --user-email <e-mail>              # preview
    uv run python scripts/check_okx_stop.py --user-email <e-mail> --confirm
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from decimal import Decimal
from typing import Final

from check_okx_round_trip import DEFAULT_INST, NOTHING_SENT, ORDER, Fill, Sleep, Trader
from check_okx_write import HttpRawOkx, RawOkx, accepted, client_order_id, first
from probe_credentials import add_user_email_argument, vault_okx_credentials

from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.signer import OkxSigner

DEFAULT_DISTANCE: Final = Decimal("0.0015")
MIN_DISTANCE: Final = Decimal("0.0005")
MAX_DISTANCE: Final = Decimal("0.02")
DEFAULT_WAIT_MINUTES: Final = 15
MAX_WAIT_MINUTES: Final = 60
POLL_SECONDS: Final = 10
NOT_FIRED: Final = 2


async def run_stop_probe(  # noqa: PLR0913 -- the probe's options, passed through
    okx: RawOkx,
    *,
    inst: str,
    confirm: bool,
    contracts: Decimal | None,
    distance: Decimal,
    wait_minutes: int,
    say: Callable[[str], object] = print,
    sleep: Sleep = asyncio.sleep,
) -> int:
    trader = Trader(okx, inst, say=say, sleep=sleep)
    if not 1 <= wait_minutes <= MAX_WAIT_MINUTES:
        trader.refuse(f"--wait-minutes must be 1 to {MAX_WAIT_MINUTES}, got {wait_minutes}")
        return 1
    plan = await trader.plan(
        contracts=contracts, distance=distance, bounds=(MIN_DISTANCE, MAX_DISTANCE)
    )
    if plan is None:
        return 1
    if not confirm:
        say(
            f"\nPREVIEW: would open {plan.size} contracts long on {inst} with a stop at"
            f" {plan.trigger} and wait up to {wait_minutes} minutes for it to fire;"
            f" {NOTHING_SENT}. Add --confirm."
        )
        return 0

    failures: list[str] = []
    fired = False
    try:
        own, stop_id = client_order_id(), client_order_id()
        opening = await trader.open_with_stop(plan, own, stop_id)
        if not accepted(opening):
            failures.append("the opening was refused")
            return 1
        open_fills = await trader.fills_of(str(first(opening).get("ordId")), "the opening's fills")
        held = await trader.position()
        stop_rows = [
            row for row in await trader.resting_stops() if row.get("algoClOrdId") == stop_id
        ]
        algo_id = str(stop_rows[0].get("algoId")) if stop_rows else ""

        say(f"\nwaiting up to {wait_minutes} minutes for the stop at {plan.trigger} to fire")
        for _ in range(wait_minutes * 60 // POLL_SECONDS):
            await sleep(POLL_SECONDS)
            if await trader.position(quiet=True) == 0:
                fired = True
                break

        if not fired:
            say(f"\nthe stop did not fire in {wait_minutes} minutes; closing at market")
            closing = await trader.close(held or plan.size, "close, market sell reduce-only")
            if not accepted(closing):
                failures.append("the close was refused")
                return 1
            close_fills = await trader.fills_of(
                str(first(closing).get("ordId")), "the close's fills"
            )
            trader.report_cost(
                (("opening", open_fills), ("close", close_fills)), plan.ct_val, failures
            )
            return NOT_FIRED

        say("\nthe position went flat: the stop fired")
        await trader.position()
        trader.show(
            "the stop, read by its algoClOrdId",
            await okx.get("/api/v5/trade/order-algo", {"algoClOrdId": stop_id}),
        )
        history = await okx.get(
            "/api/v5/trade/orders-algo-history", {"ordType": "conditional", "algoId": algo_id}
        )
        trader.show("the stop, in the algo order history", history)
        order_ids = [str(order_id) for order_id in first(history).get("ordIdList") or []]
        stop_fills: list[Fill] = []
        for order_id in order_ids:
            trader.show(
                "the order the stop placed",
                await okx.get(ORDER, {"instId": inst, "ordId": order_id}),
            )
            stop_fills += await trader.fills_of(order_id, "the stop's fills")
        if not order_ids:
            failures.append("the fired stop named no order to read its fills by")
            trader.show(
                "the instrument's latest fills",
                await okx.get(
                    "/api/v5/trade/fills", {"instType": "SWAP", "instId": inst, "limit": "5"}
                ),
            )
        else:
            trader.report_cost(
                (("opening", open_fills), ("stop", stop_fills)), plan.ct_val, failures
            )
        await trader.balance("after")
    finally:
        await trader.clean_up(failures)
        if not fired and not failures:
            say("\nSTOP DID NOT FIRE: nothing about a fired stop was learnt; run it again.")

    if failures:
        return 1
    say("\nSTOP PROBE DONE")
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
    parser.add_argument(
        "--wait-minutes",
        type=int,
        default=DEFAULT_WAIT_MINUTES,
        help=f"how long to wait for the stop to fire (1 to {MAX_WAIT_MINUTES})",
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
            return await run_stop_probe(
                HttpRawOkx(http, signer),
                inst=args.inst,
                confirm=args.confirm,
                contracts=args.contracts,
                distance=args.distance,
                wait_minutes=args.wait_minutes,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
