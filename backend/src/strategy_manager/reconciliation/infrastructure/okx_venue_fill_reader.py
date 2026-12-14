"""Implements ``VenueFillReaderPort`` over the OKX trade client.

The client (``OkxTradeClient.fills_history``) owns paging and the ``max_pages`` bound,
which RAISES rather than truncating. This reader owns what is venue-agnostic business
rule (design decision 9), as the Bybit and Binance readers do: ``side`` as
``'BUY'``/``'SELL'``, a non-positive quantity refused, and a transport failure turned
into the ONE exception a booking sweep may swallow per discrepancy.

Size and fee are converted by the futures adapter's own ``to_domain_fill`` (contracts
back to base through the instrument, OKX's negative fee flipped into the ledger's
charge), so a fill booked by reconciliation is the very number an order's own settle
would have booked.

**The symbol is asked and answered in two spellings.** ``symbol`` arrives as the market
key or the alert's (``STXUSDT``, ``STXUSDT.P``); OKX is asked for ``STX-USDT-SWAP``
(``venue_symbol``, the adapter's own mapping), and each fill is reported as
``STXUSDT``. ``PrepareBooking`` compares ``market_key(fill.symbol)`` with the
discrepancy's, and OKX's name would never match it.
"""

from datetime import UTC, datetime, timedelta

from strategy_manager.execution.domain.fill import Fill
from strategy_manager.execution.infrastructure.okx_futures_exchange import (
    SETTLEMENT_CURRENCY,
    to_domain_fill,
    venue_symbol,
)
from strategy_manager.reconciliation.application.ports import (
    PoolKey,
    VenueFill,
    VenueFillReadError,
)
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.trade_client import OkxFill, OkxTradeClient

_EPOCH = datetime.fromtimestamp(0, UTC)
_MILLISECOND = timedelta(milliseconds=1)

# OKX's own spelling, normalised to this project's convention. Anything else is a shape
# this reader has never seen and must not guess at.
_SIDE_MAP = {"buy": "BUY", "sell": "SELL"}


class OkxVenueFillReader:
    """Implements ``VenueFillReaderPort`` for the OKX ``usdt-m`` pool."""

    exchange = "okx"
    venues = frozenset({"usdt-m"})

    def __init__(self, client: OkxTradeClient, *, max_pages: int) -> None:
        self._client = client
        self._max_pages = max_pages

    async def fills_in_window(
        self, pool: PoolKey, symbol: str, start: datetime, end: datetime
    ) -> list[VenueFill]:
        _, _, settlement_currency = pool
        if settlement_currency != SETTLEMENT_CURRENCY:
            raise VenueFillReadError(
                f"OKX serves only {SETTLEMENT_CURRENCY} pools, not {settlement_currency}"
            )
        try:
            inst_id = venue_symbol(symbol)
        except InvariantViolation as exc:
            raise VenueFillReadError(
                f"OKX fill window read for pool {pool} symbol {symbol}: {exc}"
            ) from exc
        market = f"{inst_id.split('-')[0]}{settlement_currency}"
        try:
            instrument = await self._client.instrument(inst_id)
            fills = await self._client.fills_history(
                inst_id, _to_millis(start), _to_millis(end), max_pages=self._max_pages
            )
        except OkxApiError as exc:
            raise VenueFillReadError(
                f"OKX fill window read failed for pool {pool} symbol {symbol}: {exc}"
            ) from exc
        return [_to_venue_fill(fill, to_domain_fill(fill, instrument), market) for fill in fills]


def _to_venue_fill(fill: OkxFill, converted: Fill, market: str) -> VenueFill:
    side = _SIDE_MAP.get(fill.side)
    if side is None:
        raise VenueFillReadError(
            f"OKX fill {fill.trade_id} reports side {fill.side!r}; only buy/sell are recognised"
        )
    if converted.quantity <= 0:
        raise VenueFillReadError(
            f"OKX fill {fill.trade_id} reports non-positive quantity {converted.quantity}"
        )
    return VenueFill(
        exchange_fill_id=converted.exchange_fill_id,
        exchange_order_id=converted.exchange_order_id or None,
        symbol=market,
        side=side,
        quantity=converted.quantity,
        price=converted.price,
        fee=converted.fee,
        fee_currency=converted.fee_currency,
        filled_at=converted.filled_at,
    )


def _to_millis(moment: datetime) -> int:
    """Whole milliseconds since the epoch by integer division, so no float stands
    between the window and the venue's ``ts`` filter."""
    return (moment - _EPOCH) // _MILLISECOND
