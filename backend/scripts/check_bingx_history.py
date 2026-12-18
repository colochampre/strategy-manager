"""Live probe: what BingX's history and public price endpoints actually answer (bingx BX.7).

GET-only. Places nothing, changes no setting and sends no POST or DELETE. The reconciliation
readers and the price sources were built from BingX's published reference, and these are the
assumptions nobody has seen answered:

  catalogue        the public listing serves the market, as a bare market key;
  mark price       ``premiumIndex`` parses to a positive price;
  candle           ``markPriceKlines`` returns the asked minute's candle, which parses;
  begin filter     ``allFillOrders`` drops a fill whose time is before ``startTs``;
  end filter       and one whose time is after ``endTs``;
  fill ids unique  no two fills of the window share the id built from order id, time, volume
                   and price (D5): a collision would make two fills one in the ledger.

Each check prints PASS, FAIL or UNSETTLED. UNSETTLED means the account has no fill to tell
with, never a pass. These lines carry no verdict, they are what the owner records:

  - the field names of the first raw candle and the type of its ``openTime`` and ``close``
    (the shape is unverified);
  - whether a fill exactly at the window's edge is kept;
  - the most fills any one order produced, and the row count against the unverified cap;
  - whether BingX refuses a window that reaches past 7 days, and with which code.

Fill ids and order ids are printed only as their length. Exit code: 0 when every check passed,
1 when any failed, 2 when none failed but some could not be settled.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_bingx_history.py --user-email <e-mail> [--symbol SOLUSDT]
"""

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from probe_credentials import add_user_email_argument, announce, vault_credentials

from strategy_manager.execution.domain.market_symbol import market_key
from strategy_manager.execution.infrastructure.bingx_futures_exchange import venue_symbol
from strategy_manager.execution.infrastructure.venue_mark_prices import BingxPublicMarkPrices
from strategy_manager.reconciliation.infrastructure.reconciled_close_prices import (
    PublicReconciledClosePrices,
)
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.domain.money import Exchange
from strategy_manager.shared.infrastructure.bingx import EXCHANGE
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.factory import signed_transport
from strategy_manager.shared.infrastructure.bingx.http import bingx_http_client
from strategy_manager.shared.infrastructure.bingx.market_data import (
    MARK_PRICE_KLINES_PATH,
    ONE_MINUTE,
)
from strategy_manager.shared.infrastructure.bingx.public_catalogue import BingxPublicCatalogue
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    FILL_WINDOW_ROW_CAP,
    FILLS_PATH,
    MAX_FILL_WINDOW_MS,
    BingxFill,
    BingxTradeClient,
)
from strategy_manager.shared.infrastructure.bingx.transport import BingxPublicTransport

HOUR_MS: Final = 3_600_000
MINUTE_MS: Final = 60_000
CANDLE_MINUTES_BACK: Final = 5

PASS: Final = "PASS"
FAIL: Final = "FAIL"
UNSETTLED: Final = "UNSETTLED"

Say = Callable[[str], None]


def _masked(value: str) -> str:
    return f"<{len(value)} chars>"


def _when(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat(timespec="milliseconds")


def _fill_line(fill: BingxFill) -> str:
    return (
        f"  {_when(fill.filled_ms)}  {fill.side:<4}  {fill.quantity} at {fill.price}  "
        f"fee {fill.fee} {fill.fee_currency}  order {_masked(fill.order_id)}  "
        f"fill {_masked(fill.fill_id)}"
    )


def _candle_shape(raw: Any) -> str:
    """The field names of the first candle and the type names of ``openTime`` and ``close``:
    no figure, no value."""
    if not isinstance(raw, list):
        return f"the answer is a {type(raw).__name__}, not a list"
    if not raw:
        return "the answer holds no candle"
    first = raw[0]
    if not isinstance(first, dict):
        return f"the first candle is a {type(first).__name__}"
    names = ", ".join(sorted(first))
    open_time = type(first["openTime"]).__name__ if "openTime" in first else "absent"
    close = type(first["close"]).__name__ if "close" in first else "absent"
    return f"fields {names}; openTime is {open_time}, close is {close}"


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


async def run_history_probe(  # noqa: PLR0913 -- one callable per venue read, keyword-only
    *,
    catalogue: Callable[[], Awaitable[tuple[str, ...]]],
    mark: Callable[[], Awaitable[Decimal]],
    candle: Callable[[datetime], Awaitable[Decimal]],
    raw_candle: Callable[[int], Awaitable[Any]],
    fills: Callable[[int, int], Awaitable[list[BingxFill]]],
    seven_day: Callable[[int, int], Awaitable[int]],
    market: str,
    now_ms: int,
    say: Say = print,
) -> int:
    verdicts: list[str] = []
    minute_ms = (now_ms // MINUTE_MS - CANDLE_MINUTES_BACK) * MINUTE_MS
    minute = datetime.fromtimestamp(minute_ms / 1000, tz=UTC)

    async def listed() -> tuple[str, str]:
        served = await catalogue()
        if market in served:
            return PASS, f"{market} is served, among {len(served)} USDT perpetuals"
        return FAIL, f"{market} is not among the {len(served)} served USDT perpetuals"

    async def marked() -> tuple[str, str]:
        price = await mark()
        return (PASS if price > 0 else FAIL), f"{market} at {price}"

    async def candled() -> tuple[str, str]:
        try:
            say(f"  raw candle: {_candle_shape(await raw_candle(minute_ms))}")
        except Exception as exc:  # noqa: BLE001 -- the raw read is a record, never fatal
            say(f"  raw candle read failed: {type(exc).__name__}: {exc}")
        close = await candle(minute)
        return (PASS if close > 0 else FAIL), f"the minute {minute.isoformat()} closed at {close}"

    await _check("catalogue", say, verdicts, listed)
    await _check("mark price", say, verdicts, marked)
    await _check("candle", say, verdicts, candled)

    start_ms = now_ms - (MAX_FILL_WINDOW_MS - HOUR_MS)
    held: list[BingxFill] = []

    try:
        held.extend(await fills(start_ms, now_ms))
    except Exception as exc:  # noqa: BLE001 -- reported, then every window check fails
        say(f"the window could not be read: {type(exc).__name__}: {exc}")
        for name in ("begin filter", "end filter", "fill ids unique"):
            verdicts.append(FAIL)
            say(f"{FAIL} {name}: the window read failed")
        await _seven_day_limit(seven_day, now_ms, say)
        return _finish(verdicts, say)

    say(f"{len(held)} fills in the last 7 days less an hour:")
    for fill in held:
        say(_fill_line(fill))
    say(f"  {len(held)} rows; the cap is unverified, {FILL_WINDOW_ROW_CAP} or more is refused")
    if held:
        busiest = max(Counter(fill.order_id for fill in held).values())
        say(f"  one order produced {busiest} fills at most")

    oldest = min(held, key=lambda fill: fill.filled_ms) if held else None

    async def begins() -> tuple[str, str]:
        if oldest is None:
            return UNSETTLED, "no fill in the window to test against"
        edge = oldest.filled_ms
        kept = any(f.fill_id == oldest.fill_id for f in await fills(edge, now_ms))
        dropped = not any(f.fill_id == oldest.fill_id for f in await fills(edge + 1, now_ms))
        say(f"  begin is {'inclusive' if kept else 'exclusive'} (a fill exactly at startTs)")
        if dropped:
            return PASS, "a fill before startTs is dropped"
        return FAIL, "a fill 1 ms before startTs was still returned"

    async def ends() -> tuple[str, str]:
        if oldest is None:
            return UNSETTLED, "no fill in the window to test against"
        edge = oldest.filled_ms
        kept = any(f.fill_id == oldest.fill_id for f in await fills(start_ms, edge))
        dropped = not any(f.fill_id == oldest.fill_id for f in await fills(start_ms, edge - 1))
        say(f"  end is {'inclusive' if kept else 'exclusive'} (a fill exactly at endTs)")
        if dropped:
            return PASS, "a fill after endTs is dropped"
        return FAIL, "a fill 1 ms after endTs was still returned"

    async def unique() -> tuple[str, str]:
        if not held:
            return UNSETTLED, "no fill in the window to test against"
        counts = Counter(fill.fill_id for fill in held)
        colliding = sum(count - 1 for count in counts.values())
        if colliding:
            return FAIL, f"{colliding} fill(s) share an id with another of the {len(held)} fills"
        return PASS, f"{len(held)} fills, {len(counts)} distinct ids"

    await _check("begin filter", say, verdicts, begins)
    await _check("end filter", say, verdicts, ends)
    await _check("fill ids unique", say, verdicts, unique)
    await _seven_day_limit(seven_day, now_ms, say)
    return _finish(verdicts, say)


async def _seven_day_limit(
    seven_day: Callable[[int, int], Awaitable[int]], now_ms: int, say: Say
) -> None:
    """Report only: whether BingX serves a window that reaches past 7 days. Never a verdict."""
    start_ms = now_ms - MAX_FILL_WINDOW_MS - HOUR_MS
    try:
        rows = await seven_day(start_ms, now_ms)
    except BingxApiError as exc:
        say(f"  seven-day limit: BingX refused a window past 7 days, code {exc.code}: {exc}")
        return
    except Exception as exc:  # noqa: BLE001 -- a record, never fatal
        say(f"  seven-day limit: the read failed: {type(exc).__name__}: {exc}")
        return
    say(f"  seven-day limit: a window past 7 days was answered with {rows} rows")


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
    pair = venue_symbol(args.symbol)

    settings = get_settings()
    async with vault_credentials(settings, EXCHANGE, user_email=args.user_email) as vaulted:
        credentials = BingxCredentials(api_key=vaulted.api_key, api_secret=vaulted.api_secret)
        announce(vaulted, f"vault ({EXCHANGE})")
        async with (
            bingx_http_client(
                base_url=settings.bingx_base_url, timeout_seconds=settings.bingx_timeout_seconds
            ) as http,
            signed_transport(settings, credentials) as signed,
        ):
            client = BingxTradeClient(signed)
            closes = PublicReconciledClosePrices(
                bybit_base_url=settings.bybit_base_url,
                binance_base_url=settings.binance_futures_base_url,
                okx_base_url=settings.okx_base_url,
                bingx_base_url=settings.bingx_base_url,
                timeout_seconds=settings.bingx_timeout_seconds,
            )

            async def catalogue() -> tuple[str, ...]:
                return await BingxPublicCatalogue(BingxPublicTransport(http)).tradable_perpetuals(
                    "USDT"
                )

            async def mark() -> Decimal:
                return await BingxPublicMarkPrices(
                    settings.bingx_base_url, settings.bingx_timeout_seconds
                ).mark_price(args.symbol)

            async def candle(minute: datetime) -> Decimal:
                return await closes.candle_close(Exchange.BINGX.value, market, minute)

            async def raw_candle(minute_ms: int) -> Any:
                return await BingxPublicTransport(http).get(
                    MARK_PRICE_KLINES_PATH,
                    {
                        "symbol": pair,
                        "interval": ONE_MINUTE,
                        "startTime": str(minute_ms),
                        "endTime": str(minute_ms + MINUTE_MS - 1),
                        "limit": "1",
                    },
                )

            async def fills(start_ms: int, end_ms: int) -> list[BingxFill]:
                return await client.fills_in_window(pair, start_ms=start_ms, end_ms=end_ms)

            async def seven_day(start_ms: int, end_ms: int) -> int:
                data = await signed.get(
                    FILLS_PATH,
                    {
                        "symbol": pair,
                        "tradingUnit": "COIN",
                        "startTs": str(start_ms),
                        "endTs": str(end_ms),
                    },
                )
                rows = data.get("fill_orders") if isinstance(data, dict) else data
                return len(rows) if isinstance(rows, list) else 0

            return await run_history_probe(
                catalogue=catalogue,
                mark=mark,
                candle=candle,
                raw_candle=raw_candle,
                fills=fills,
                seven_day=seven_day,
                market=market,
                now_ms=int(datetime.now(UTC).timestamp() * 1000),
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
