"""Live probe: what OKX's history and public price endpoints actually answer (okx D12, D13).

GET-only. Places nothing and changes no setting. The reconciliation readers and the price
sources were built from OKX's published reference, and these are the assumptions nobody has
seen answered:

  catalogue    the public SWAP listing serves the market, as a bare market key;
  mark price   ``public/mark-price`` parses to a positive price;
  candle       ``market/mark-price-candles`` returns the asked minute's candle (``after`` is
               the minute's END, because ``after`` returns OLDER records);
  begin filter ``fills-history`` drops a fill whose ``ts`` is before ``begin``;
  end filter   and one whose ``ts`` is after ``end``;
  paging       ``after`` set to a fill's ``billId`` returns the next OLDER fill.

Each check prints PASS, FAIL or UNSETTLED. UNSETTLED means the account has too few fills to
tell (two are needed for paging), never a pass. The window edges are reported too: whether a
fill exactly at ``begin`` or ``end`` is kept. Fill ids are printed only as their length.

Exit code: 0 when every check passed, 1 when any failed, 2 when none failed but some could
not be settled.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_okx_history.py --user-email <e-mail> [--symbol SOLUSDT]
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from probe_credentials import add_user_email_argument, vault_okx_credentials

from strategy_manager.execution.domain.market_symbol import market_key
from strategy_manager.execution.infrastructure.okx_futures_exchange import venue_symbol
from strategy_manager.execution.infrastructure.venue_mark_prices import OkxPublicMarkPrices
from strategy_manager.reconciliation.infrastructure.reconciled_close_prices import (
    PublicReconciledClosePrices,
)
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.domain.money import Exchange
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.public_catalogue import OkxPublicCatalogue
from strategy_manager.shared.infrastructure.okx.signer import OkxSigner
from strategy_manager.shared.infrastructure.okx.trade_client import (
    FILLS_HISTORY_PATH,
    OkxFill,
    OkxTradeClient,
)
from strategy_manager.shared.infrastructure.okx.transport import (
    OkxPublicTransport,
    OkxTransport,
)

DAY_MS: Final = 86_400_000
MINUTE_MS: Final = 60_000
WINDOW_DAYS: Final = 90
CANDLE_MINUTES_BACK: Final = 5
MAX_PAGES: Final = 10

PASS: Final = "PASS"
FAIL: Final = "FAIL"
UNSETTLED: Final = "UNSETTLED"

Say = Callable[[str], None]


def _masked(value: str) -> str:
    return f"<{len(value)} chars>"


def _when(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat(timespec="milliseconds")


def _fill_line(fill: OkxFill) -> str:
    return (
        f"  {_when(fill.timestamp_ms)}  {fill.side:<4}  subType {fill.sub_type}  "
        f"{fill.contracts} contracts at {fill.price}  fee {fill.fee} {fill.fee_currency}  "
        f"trade {_masked(fill.trade_id)}  order {_masked(fill.order_id)}  "
        f"bill {_masked(fill.bill_id)}"
    )


async def _check(
    name: str, say: Say, verdicts: list[str], body: Callable[[], Awaitable[tuple[str, str]]]
) -> None:
    """Runs one check; one that raises fails alone, and the next ones still run."""
    try:
        verdict, detail = await body()
    except Exception as exc:  # noqa: BLE001 -- a probe reports every failure, it never stops
        verdict, detail = FAIL, f"{type(exc).__name__}: {exc}"
    verdicts.append(verdict)
    say(f"{verdict} {name}: {detail}")


async def run_history_probe(
    *,
    catalogue: Callable[[], Awaitable[tuple[str, ...]]],
    mark: Callable[[], Awaitable[Decimal]],
    candle: Callable[[datetime], Awaitable[Decimal]],
    fills: Callable[[int, int], Awaitable[list[OkxFill]]],
    page: Callable[[str], Awaitable[list[dict[str, Any]]]],
    market: str,
    now_ms: int,
    say: Say = print,
) -> int:
    verdicts: list[str] = []

    async def listed() -> tuple[str, str]:
        served = await catalogue()
        if market in served:
            return PASS, f"{market} is served, among {len(served)} USDT perpetuals"
        return FAIL, f"{market} is not among the {len(served)} served USDT perpetuals"

    async def marked() -> tuple[str, str]:
        price = await mark()
        return (PASS if price > 0 else FAIL), f"{market} at {price}"

    async def candled() -> tuple[str, str]:
        minute = datetime.fromtimestamp((now_ms // MINUTE_MS - CANDLE_MINUTES_BACK) * 60, tz=UTC)
        close = await candle(minute)
        return (PASS if close > 0 else FAIL), f"the minute {minute.isoformat()} closed at {close}"

    await _check("catalogue", say, verdicts, listed)
    await _check("mark price", say, verdicts, marked)
    await _check("candle", say, verdicts, candled)

    begin_ms = now_ms - WINDOW_DAYS * DAY_MS
    held: list[OkxFill] = []

    async def window() -> None:
        held.extend(await fills(begin_ms, now_ms))
        say(f"{len(held)} fills in the last {WINDOW_DAYS} days:")
        for fill in held:
            say(_fill_line(fill))

    try:
        await window()
    except Exception as exc:  # noqa: BLE001 -- reported, then every window check fails
        say(f"the {WINDOW_DAYS}-day window could not be read: {type(exc).__name__}: {exc}")
        for name in ("begin filter", "end filter", "paging"):
            verdicts.append(FAIL)
            say(f"{FAIL} {name}: the window read failed")
        return _finish(verdicts, say)

    oldest = min(held, key=lambda fill: fill.timestamp_ms) if held else None

    async def begins() -> tuple[str, str]:
        if oldest is None:
            return UNSETTLED, "no fill in the window to test against"
        edge = oldest.timestamp_ms
        kept = any(f.bill_id == oldest.bill_id for f in await fills(edge, now_ms))
        dropped = not any(f.bill_id == oldest.bill_id for f in await fills(edge + 1, now_ms))
        say(f"  begin is {'inclusive' if kept else 'exclusive'} (a fill exactly at begin)")
        if dropped:
            return PASS, "a fill before begin is dropped"
        return FAIL, "a fill 1 ms before begin was still returned"

    async def ends() -> tuple[str, str]:
        if oldest is None:
            return UNSETTLED, "no fill in the window to test against"
        edge = oldest.timestamp_ms
        kept = any(f.bill_id == oldest.bill_id for f in await fills(begin_ms, edge))
        dropped = not any(f.bill_id == oldest.bill_id for f in await fills(begin_ms, edge - 1))
        say(f"  end is {'inclusive' if kept else 'exclusive'} (a fill exactly at end)")
        if dropped:
            return PASS, "a fill after end is dropped"
        return FAIL, "a fill 1 ms after end was still returned"

    async def pages() -> tuple[str, str]:
        if len(held) < 2:
            return UNSETTLED, f"{len(held)} fill(s); paging needs two"
        first = await page("")
        if len(first) != 1:
            return FAIL, f"a page of limit 1 held {len(first)} rows"
        second = await page(str(first[0]["billId"]))
        if len(second) != 1:
            return FAIL, f"the page after the newest fill held {len(second)} rows"
        newer, older = int(first[0]["ts"]), int(second[0]["ts"])
        if second[0]["billId"] == first[0]["billId"] or older > newer:
            return FAIL, f"the next page did not move older ({_when(newer)} then {_when(older)})"
        return PASS, f"after the newest fill came an older one ({_when(newer)} then {_when(older)})"

    await _check("begin filter", say, verdicts, begins)
    await _check("end filter", say, verdicts, ends)
    await _check("paging", say, verdicts, pages)
    return _finish(verdicts, say)


def _finish(verdicts: list[str], say: Say) -> int:
    if FAIL in verdicts:
        say(f"{verdicts.count(FAIL)} CHECK(S) FAILED")
        return 1
    if UNSETTLED in verdicts:
        say(f"NOTHING FAILED; {verdicts.count(UNSETTLED)} CHECK(S) UNSETTLED")
        return 2
    say("ALL CHECKS PASSED")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_user_email_argument(parser)
    parser.add_argument(
        "--symbol", default="SOLUSDT", help="the market the probe fills were on (SOLUSDT)"
    )
    args = parser.parse_args()
    market = market_key(args.symbol)
    inst = venue_symbol(args.symbol)

    settings = get_settings()
    async with vault_okx_credentials(settings, user_email=args.user_email) as credentials:
        print(f"Signing as ***{credentials.api_key[-4:]}  (from the vault)")
        signer = OkxSigner(credentials, SystemClock())
        async with okx_http_client(
            base_url=settings.okx_base_url, timeout_seconds=settings.okx_timeout_seconds
        ) as http:
            signed = OkxTransport(http, signer)
            client = OkxTradeClient(signed)
            closes = PublicReconciledClosePrices.from_settings(settings)

            async def catalogue() -> tuple[str, ...]:
                return await OkxPublicCatalogue(OkxPublicTransport(http)).tradable_perpetuals(
                    "USDT"
                )

            async def mark() -> Decimal:
                return await OkxPublicMarkPrices(
                    settings.okx_base_url, settings.okx_timeout_seconds
                ).mark_price(args.symbol)

            async def candle(minute: datetime) -> Decimal:
                return await closes.candle_close(Exchange.OKX.value, market, minute)

            async def fills(begin_ms: int, end_ms: int) -> list[OkxFill]:
                return await client.fills_history(inst, begin_ms, end_ms, max_pages=MAX_PAGES)

            async def page(after: str) -> list[dict[str, Any]]:
                params = {"instType": "SWAP", "instId": inst, "limit": "1"}
                if after:
                    params["after"] = after
                return await signed.get(FILLS_HISTORY_PATH, params)

            return await run_history_probe(
                catalogue=catalogue,
                mark=mark,
                candle=candle,
                fills=fills,
                page=page,
                market=market,
                now_ms=int(datetime.now(UTC).timestamp() * 1000),
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
