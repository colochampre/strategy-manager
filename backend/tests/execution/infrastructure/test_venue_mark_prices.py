"""The public mark-price readers a simulated fill is priced with (decision 35).

Each one is driven over ``httpx.MockTransport``: no network, no credential
(rule 1). The symbol arrives in TradingView's spelling, ``STXUSDT.P``, and the
venue is asked for its bare ``STXUSDT``. Every refusal the parser owns is
pinned by the read clients' own tests; one per venue here proves the public
reader goes through that parser rather than a looser one of its own.
"""

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from strategy_manager.execution.infrastructure.venue_mark_prices import (
    BinancePublicMarkPrices,
    BingxPublicMarkPrices,
    BybitPublicMarkPrices,
    OkxPublicMarkPrices,
    public_mark_prices,
)
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.binance.errors import BinanceApiError
from strategy_manager.shared.infrastructure.binance.read_client import PREMIUM_INDEX_PATH
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.http import USER_AGENT as BINGX_USER_AGENT
from strategy_manager.shared.infrastructure.bingx.market_data import (
    PREMIUM_INDEX_PATH as BINGX_PREMIUM_INDEX_PATH,
)
from strategy_manager.shared.infrastructure.bybit.errors import BybitApiError
from strategy_manager.shared.infrastructure.bybit.read_client import TICKERS_PATH
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.http import USER_AGENT
from strategy_manager.shared.infrastructure.okx.mark_price import (
    MARK_PRICE_PATH as OKX_MARK_PRICE_PATH,
)

TRADINGVIEW_SYMBOL = "STXUSDT.P"
VENUE_SYMBOL = "STXUSDT"
OKX_INST_ID = "STX-USDT-SWAP"


def _bybit_ticker(symbol: str = VENUE_SYMBOL, mark: str = "0.4633") -> dict[str, Any]:
    return {
        "retCode": 0,
        "retMsg": "OK",
        "result": {
            "category": "linear",
            "list": [{"symbol": symbol, "lastPrice": "0.4700", "markPrice": mark}],
        },
    }


def _premium_index(symbol: str = VENUE_SYMBOL, mark: str = "0.4633") -> dict[str, Any]:
    return {"symbol": symbol, "markPrice": mark, "indexPrice": "0.4630"}


class Recorder:
    """Answers every request with one body and remembers what was asked."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, content=json.dumps(self.body))

        return httpx.MockTransport(handle)


def _no_key_header(request: httpx.Request) -> bool:
    return not any(
        name.lower().startswith(("x-bapi", "x-mbx")) for name in request.headers
    )


async def test_bybit_reads_the_linear_mark_price_of_the_bare_symbol_with_no_key() -> None:
    venue = Recorder(_bybit_ticker())
    prices = BybitPublicMarkPrices("https://bybit.test", 5.0, venue.transport())

    assert await prices.mark_price(TRADINGVIEW_SYMBOL) == Decimal("0.4633")

    [request] = venue.requests
    assert request.url.path == TICKERS_PATH
    assert dict(request.url.params) == {"category": "linear", "symbol": VENUE_SYMBOL}
    assert request.url.host == "bybit.test"
    assert _no_key_header(request)
    assert "sign" not in request.url.query.decode()


async def test_bybit_refuses_another_symbols_ticker_rather_than_pricing_with_it() -> None:
    venue = Recorder(_bybit_ticker(symbol="BTCUSDT", mark="78055.30"))
    prices = BybitPublicMarkPrices("https://bybit.test", 5.0, venue.transport())

    with pytest.raises(BybitApiError):
        await prices.mark_price(TRADINGVIEW_SYMBOL)


async def test_binance_reads_the_premium_index_mark_price_of_the_bare_symbol_with_no_key() -> None:
    venue = Recorder(_premium_index())
    prices = BinancePublicMarkPrices("https://binance.test", 5.0, venue.transport())

    assert await prices.mark_price(TRADINGVIEW_SYMBOL) == Decimal("0.4633")

    [request] = venue.requests
    assert request.url.path == PREMIUM_INDEX_PATH
    assert dict(request.url.params) == {"symbol": VENUE_SYMBOL}
    assert request.url.host == "binance.test"
    assert _no_key_header(request)
    assert "signature" not in request.url.query.decode()


async def test_binance_refuses_a_zero_mark_price_rather_than_pricing_with_it() -> None:
    venue = Recorder(_premium_index(mark="0"))
    prices = BinancePublicMarkPrices("https://binance.test", 5.0, venue.transport())

    with pytest.raises(BinanceApiError):
        await prices.mark_price(TRADINGVIEW_SYMBOL)


def _okx_mark(inst_id: str = OKX_INST_ID, mark: str = "0.4633") -> dict[str, Any]:
    return {
        "code": "0",
        "msg": "",
        "data": [{"instType": "SWAP", "instId": inst_id, "markPx": mark, "ts": "1"}],
    }


@pytest.mark.parametrize("symbol", [TRADINGVIEW_SYMBOL, VENUE_SYMBOL])
async def test_okx_reads_the_swap_mark_price_in_okxs_own_spelling_with_no_key(
    symbol: str,
) -> None:
    venue = Recorder(_okx_mark())
    prices = OkxPublicMarkPrices("https://okx.test", 5.0, venue.transport())

    assert await prices.mark_price(symbol) == Decimal("0.4633")

    [request] = venue.requests
    assert request.url.path == OKX_MARK_PRICE_PATH
    assert dict(request.url.params) == {"instType": "SWAP", "instId": OKX_INST_ID}
    assert request.url.host == "okx.test"
    assert request.headers["User-Agent"] == USER_AGENT
    assert not any(name.upper().startswith("OK-ACCESS") for name in request.headers)


async def test_okx_refuses_another_instruments_mark_rather_than_pricing_with_it() -> None:
    venue = Recorder(_okx_mark(inst_id="BTC-USDT-SWAP", mark="99000"))
    prices = OkxPublicMarkPrices("https://okx.test", 5.0, venue.transport())

    with pytest.raises(OkxApiError):
        await prices.mark_price(TRADINGVIEW_SYMBOL)


async def test_production_reads_each_exchange_from_its_own_configured_host() -> None:
    settings = get_settings()
    asked: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path == TICKERS_PATH:
            return httpx.Response(200, content=json.dumps(_bybit_ticker(mark="0.46")))
        if request.url.path == OKX_MARK_PRICE_PATH:
            return httpx.Response(200, content=json.dumps(_okx_mark(mark="0.48")))
        if request.url.path == BINGX_PREMIUM_INDEX_PATH:
            return httpx.Response(200, content=json.dumps(_bingx_mark(mark="0.49")))
        return httpx.Response(200, content=json.dumps(_premium_index(mark="0.47")))

    prices = public_mark_prices(settings, httpx.MockTransport(handle))

    assert sorted(prices) == ["binance", "bingx", "bybit", "okx"]
    assert await prices["bybit"].mark_price(TRADINGVIEW_SYMBOL) == Decimal("0.46")
    assert await prices["binance"].mark_price(TRADINGVIEW_SYMBOL) == Decimal("0.47")
    assert await prices["okx"].mark_price(TRADINGVIEW_SYMBOL) == Decimal("0.48")
    assert await prices["bingx"].mark_price(TRADINGVIEW_SYMBOL) == Decimal("0.49")
    bybit, binance, okx, bingx = asked
    assert (bingx.url.host, bingx.url.path) == (
        httpx.URL(settings.bingx_base_url).host,
        BINGX_PREMIUM_INDEX_PATH,
    )
    assert bingx.url.params["symbol"] == BINGX_SYMBOL
    assert (okx.url.host, okx.url.path) == (
        httpx.URL(settings.okx_base_url).host,
        OKX_MARK_PRICE_PATH,
    )
    assert (bybit.url.host, bybit.url.path) == (
        httpx.URL(settings.bybit_base_url).host,
        TICKERS_PATH,
    )
    assert (binance.url.host, binance.url.path) == (
        httpx.URL(settings.binance_futures_base_url).host,
        PREMIUM_INDEX_PATH,
    )


BINGX_SYMBOL = "STX-USDT"


def _bingx_mark(symbol: str = BINGX_SYMBOL, mark: str = "0.4633") -> dict[str, Any]:
    return {"code": 0, "msg": "", "data": {"symbol": symbol, "markPrice": mark}}


@pytest.mark.parametrize("symbol", [TRADINGVIEW_SYMBOL, VENUE_SYMBOL])
async def test_bingx_reads_the_premium_index_mark_in_bingxs_own_spelling_with_no_key(
    symbol: str,
) -> None:
    venue = Recorder(_bingx_mark())
    prices = BingxPublicMarkPrices("https://bingx.test", 5.0, venue.transport())

    assert await prices.mark_price(symbol) == Decimal("0.4633")

    [request] = venue.requests
    assert request.url.path == BINGX_PREMIUM_INDEX_PATH
    assert dict(request.url.params) == {"symbol": BINGX_SYMBOL}
    assert request.url.host == "bingx.test"
    assert request.headers["User-Agent"] == BINGX_USER_AGENT
    assert "X-BX-APIKEY" not in request.headers
    assert "signature" not in request.url.query.decode()


async def test_bingx_refuses_another_symbols_mark_rather_than_pricing_with_it() -> None:
    venue = Recorder(_bingx_mark(symbol="BTC-USDT", mark="99000"))
    prices = BingxPublicMarkPrices("https://bingx.test", 5.0, venue.transport())

    with pytest.raises(BingxApiError):
        await prices.mark_price(TRADINGVIEW_SYMBOL)
