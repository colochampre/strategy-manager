"""``PublicReconciledClosePrices``: implements ``ReconciledClosePricesPort`` (manual-trading
MT.5a). The price a reconciled close is booked at, read from each venue's PUBLIC market
data: it builds on the public transports, which cannot sign, so it has no credential to leak
and no way to authenticate.

* ``candle_close``: the close of the 1-minute MARK-price candle of the minute the flat venue
  was first observed (Binance ``GET /fapi/v1/markPriceKlines``, Bybit ``GET
  /v5/market/mark-price-kline``, category ``linear``). The mark, not the last trade, for the
  reason every other price here is: it is the price margin and liquidation are computed from,
  and one print on a thin book cannot move it.
* ``mark_price``: the current mark price, the fallback when the candle cannot be read. It
  reuses the public readers the simulated exchange prices with, so both refuse the same
  answers.

Each read opens its own HTTP client, as ``venue_mark_prices`` does, so nothing outlives a
call. Every failure, the venue's own error included, becomes ONE ``ClosePriceReadError``;
nothing is swallowed here, because the use case that asks logs which source it fell back to.
"""

from datetime import UTC, datetime
from decimal import Decimal

import httpx

from strategy_manager.execution.infrastructure.venue_mark_prices import (
    BinancePublicMarkPrices,
    BybitPublicMarkPrices,
    MarkPriceSource,
)
from strategy_manager.reconciliation.application.ports import ClosePriceReadError
from strategy_manager.shared.config import Settings
from strategy_manager.shared.domain.money import Exchange
from strategy_manager.shared.infrastructure.binance import mark_price_klines as binance_klines
from strategy_manager.shared.infrastructure.binance.errors import BinanceError
from strategy_manager.shared.infrastructure.binance.transport import BinancePublicTransport
from strategy_manager.shared.infrastructure.bybit import mark_price_kline as bybit_kline
from strategy_manager.shared.infrastructure.bybit.catalogue_pages import LINEAR
from strategy_manager.shared.infrastructure.bybit.errors import BybitError
from strategy_manager.shared.infrastructure.bybit.transport import BybitPublicTransport

_MINUTE_MS = 60_000


def _minute_start_ms(at: datetime) -> int:
    """The epoch milliseconds of the minute ``at`` falls in."""
    if at.tzinfo is None:
        raise ClosePriceReadError("a candle is asked for an instant that carries no time zone")
    millis = int(at.astimezone(UTC).timestamp() * 1000)
    return millis - millis % _MINUTE_MS


class PublicReconciledClosePrices:
    """Implements ``ReconciledClosePricesPort`` for Binance and Bybit USDⓈ-M markets."""

    def __init__(
        self,
        *,
        bybit_base_url: str,
        binance_base_url: str,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_urls = {
            Exchange.BYBIT.value: bybit_base_url,
            Exchange.BINANCE.value: binance_base_url,
        }
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._marks: dict[str, MarkPriceSource] = {
            Exchange.BYBIT.value: BybitPublicMarkPrices(bybit_base_url, timeout_seconds, transport),
            Exchange.BINANCE.value: BinancePublicMarkPrices(
                binance_base_url, timeout_seconds, transport
            ),
        }

    @classmethod
    def from_settings(cls, settings: Settings) -> "PublicReconciledClosePrices":
        return cls(
            bybit_base_url=settings.bybit_base_url,
            binance_base_url=settings.binance_futures_base_url,
            timeout_seconds=max(settings.bybit_timeout_seconds, settings.binance_timeout_seconds),
        )

    async def candle_close(self, exchange: str, market: str, minute_start: datetime) -> Decimal:
        base_url = self._served(exchange)
        start = _minute_start_ms(minute_start)
        end = start + _MINUTE_MS - 1
        try:
            async with httpx.AsyncClient(
                base_url=base_url, timeout=self._timeout_seconds, transport=self._transport
            ) as http:
                if exchange == Exchange.BINANCE.value:
                    payload = await BinancePublicTransport(http).get(
                        binance_klines.MARK_PRICE_KLINES_PATH,
                        {
                            "symbol": market,
                            "interval": "1m",
                            "startTime": str(start),
                            "endTime": str(end),
                            "limit": "1",
                        },
                    )
                    return binance_klines.parse_candle_close(payload, market, start)
                result = await BybitPublicTransport(http).get(
                    bybit_kline.MARK_PRICE_KLINE_PATH,
                    {
                        "category": LINEAR,
                        "symbol": market,
                        "interval": "1",
                        "start": str(start),
                        "end": str(end),
                        "limit": "1",
                    },
                )
                return bybit_kline.parse_candle_close(result, market, start)
        except (BinanceError, BybitError, httpx.HTTPError) as exc:
            raise ClosePriceReadError(
                f"{exchange} mark-price candle of {market} at {start} could not be read: {exc}"
            ) from exc

    async def mark_price(self, exchange: str, market: str) -> Decimal:
        self._served(exchange)
        try:
            return await self._marks[exchange].mark_price(market)
        except (BinanceError, BybitError, httpx.HTTPError) as exc:
            raise ClosePriceReadError(
                f"{exchange} mark price of {market} could not be read: {exc}"
            ) from exc

    def _served(self, exchange: str) -> str:
        base_url = self._base_urls.get(exchange)
        if base_url is None:
            raise ClosePriceReadError(f"no public price source serves the exchange {exchange!r}")
        return base_url
