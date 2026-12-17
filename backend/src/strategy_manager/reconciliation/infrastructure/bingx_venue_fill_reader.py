"""Implements ``VenueFillReaderPort`` over the BingX trade client.

The client (``BingxTradeClient.fills_in_window``) reads one market's fills of every order in
one answer, refuses a window over 7 days, and refuses an answer long enough to have been cut
short. This reader owns what is venue-agnostic business rule (design decision 9), as the
Bybit, Binance and OKX readers do: ``side`` as ``'BUY'``/``'SELL'``, a non-positive quantity
refused, and a venue failure turned into the ONE exception a booking sweep may swallow per
discrepancy.

**The fill id is the adapter's own** (D5). BingX gives no fill id, so ``BingxFill.fill_id``
builds one, and the futures adapter's ``to_domain_fill`` carries it: a fill booked by
reconciliation is the very row an order's own settle would have booked, never a second one.

**The symbol is asked and answered in two spellings.** ``symbol`` arrives as the market key
or the alert's (``SOLUSDT``, ``SOLUSDT.P``); BingX is asked for ``SOL-USDT``
(``venue_symbol``, the adapter's own mapping), and each fill is reported as ``SOLUSDT``.
``PrepareBooking`` compares ``market_key(fill.symbol)`` with the discrepancy's, and BingX's
name would never match it.
"""

from datetime import UTC, datetime, timedelta

from strategy_manager.execution.domain.fill import Fill
from strategy_manager.execution.infrastructure.bingx_futures_exchange import (
    to_domain_fill,
    venue_symbol,
)
from strategy_manager.reconciliation.application.ports import (
    PoolKey,
    VenueFill,
    VenueFillReadError,
)
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.instrument import SETTLEMENT_CURRENCY
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    SIDES,
    BingxFill,
    BingxTradeClient,
)

_EPOCH = datetime.fromtimestamp(0, UTC)
_MILLISECOND = timedelta(milliseconds=1)


class BingxVenueFillReader:
    """Implements ``VenueFillReaderPort`` for the BingX ``usdt-m`` pool."""

    exchange = "bingx"
    venues = frozenset({"usdt-m"})

    def __init__(self, client: BingxTradeClient) -> None:
        self._client = client

    async def fills_in_window(
        self, pool: PoolKey, symbol: str, start: datetime, end: datetime
    ) -> list[VenueFill]:
        _, _, settlement_currency = pool
        if settlement_currency != SETTLEMENT_CURRENCY:
            raise VenueFillReadError(
                f"BingX serves only {SETTLEMENT_CURRENCY} pools, not {settlement_currency}"
            )
        try:
            bingx_symbol = venue_symbol(symbol)
        except InvariantViolation as exc:
            raise VenueFillReadError(
                f"BingX fill window read for pool {pool} symbol {symbol}: {exc}"
            ) from exc
        market = f"{bingx_symbol.split('-')[0]}{settlement_currency}"
        try:
            fills = await self._client.fills_in_window(
                bingx_symbol, start_ms=_to_millis(start), end_ms=_to_millis(end)
            )
        except (BingxApiError, ValueError) as exc:
            # ``ValueError`` is the client refusing the window itself (over 7 days, or
            # backwards) before asking: still a read that could not be made.
            raise VenueFillReadError(
                f"BingX fill window read failed for pool {pool} symbol {symbol}: {exc}"
            ) from exc
        return [_to_venue_fill(fill, to_domain_fill(fill), market) for fill in fills]


def _to_venue_fill(fill: BingxFill, converted: Fill, market: str) -> VenueFill:
    if fill.side not in SIDES:
        raise VenueFillReadError(
            f"BingX fill {fill.fill_id} reports side {fill.side!r}; only BUY/SELL are recognised"
        )
    if converted.quantity <= 0:
        raise VenueFillReadError(
            f"BingX fill {fill.fill_id} reports non-positive quantity {converted.quantity}"
        )
    return VenueFill(
        exchange_fill_id=converted.exchange_fill_id,
        exchange_order_id=converted.exchange_order_id or None,
        symbol=market,
        side=fill.side,
        quantity=converted.quantity,
        price=converted.price,
        fee=converted.fee,
        fee_currency=converted.fee_currency,
        filled_at=converted.filled_at,
    )


def _to_millis(moment: datetime) -> int:
    """Whole milliseconds since the epoch by integer division, so no float stands between
    the window and the venue's ``startTs``/``endTs``."""
    return (moment - _EPOCH) // _MILLISECOND
