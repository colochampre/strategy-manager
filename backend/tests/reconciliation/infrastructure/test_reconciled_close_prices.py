"""``PublicReconciledClosePrices``: the price a reconciled close is booked at
(manual-trading MT.5a), read from each venue's PUBLIC market data, no key.

Driven over ``httpx.MockTransport``: no network, no credential (rule 1). The market arrives as
the reconciliation's market key, ``STXUSDT``, and is asked of the venue as such. A refusal of
any kind is ONE error, ``ClosePriceReadError``, which the use case answers by trying the other
source or booking nothing.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from strategy_manager.reconciliation.application.ports import ClosePriceReadError
from strategy_manager.reconciliation.infrastructure.reconciled_close_prices import (
    PublicReconciledClosePrices,
)

MARKET = "STXUSDT"
# 2026-11-29 02:34:56 UTC: the minute opens at 02:34:00.
FIRST_SEEN = datetime(2026, 11, 29, 2, 34, 56, tzinfo=UTC)
MINUTE_MS = int(datetime(2026, 11, 29, 2, 34, 0, tzinfo=UTC).timestamp() * 1000)
BASE = "https://venue.invalid"


class Venue:
    """One body per path, remembering every request."""

    def __init__(self, answers: dict[str, tuple[int, Any]]) -> None:
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def prices(self) -> PublicReconciledClosePrices:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            status, body = self.answers[request.url.path]
            return httpx.Response(status, content=json.dumps(body))

        return PublicReconciledClosePrices(
            bybit_base_url=BASE,
            binance_base_url=BASE,
            okx_base_url=BASE,
            bingx_base_url=BASE,
            timeout_seconds=5.0,
            transport=httpx.MockTransport(handle),
        )

    def only(self) -> httpx.Request:
        assert len(self.requests) == 1
        return self.requests[0]


def _binance_candle(close: str = "0.4633", open_time: int = MINUTE_MS) -> list[Any]:
    closed = open_time + 59_999
    return [[open_time, "0.46", "0.47", "0.459", close, "0", closed, "0", 60, "0", "0", "0"]]


def _bybit_candle(close: str = "0.4633", start: int = MINUTE_MS) -> dict[str, Any]:
    return {
        "retCode": 0,
        "retMsg": "OK",
        "result": {
            "symbol": MARKET,
            "category": "linear",
            "list": [[str(start), "0.46", "0.47", "0.459", close]],
        },
    }


async def test_binance_candle_is_asked_for_the_minute_and_its_close_read() -> None:
    venue = Venue({"/fapi/v1/markPriceKlines": (200, _binance_candle("0.46330000"))})

    price = await venue.prices().candle_close("binance", MARKET, FIRST_SEEN)

    assert price == Decimal("0.46330000")
    request = venue.only()
    assert request.url.params["symbol"] == MARKET
    assert request.url.params["interval"] == "1m"
    assert request.url.params["startTime"] == str(MINUTE_MS)
    assert request.url.params["endTime"] == str(MINUTE_MS + 59_999)
    assert request.url.params["limit"] == "1"
    assert "X-MBX-APIKEY" not in request.headers


async def test_bybit_candle_is_asked_for_the_minute_and_its_close_read() -> None:
    venue = Venue({"/v5/market/mark-price-kline": (200, _bybit_candle("0.46330000"))})

    price = await venue.prices().candle_close("bybit", MARKET, FIRST_SEEN)

    assert price == Decimal("0.46330000")
    request = venue.only()
    assert request.url.params["category"] == "linear"
    assert request.url.params["symbol"] == MARKET
    assert request.url.params["interval"] == "1"
    assert request.url.params["start"] == str(MINUTE_MS)
    assert request.url.params["end"] == str(MINUTE_MS + 59_999)
    assert request.url.params["limit"] == "1"
    assert "X-BAPI-API-KEY" not in request.headers


async def test_a_candle_of_another_minute_is_a_read_error() -> None:
    previous = _binance_candle(open_time=MINUTE_MS - 60_000)
    venue = Venue({"/fapi/v1/markPriceKlines": (200, previous)})

    with pytest.raises(ClosePriceReadError):
        await venue.prices().candle_close("binance", MARKET, FIRST_SEEN)


@pytest.mark.parametrize("exchange", ["binance", "bybit"])
async def test_a_refusing_venue_is_a_read_error(exchange: str) -> None:
    venue = Venue(
        {
            "/fapi/v1/markPriceKlines": (451, {"code": -1, "msg": "restricted"}),
            "/v5/market/mark-price-kline": (500, {}),
        }
    )

    with pytest.raises(ClosePriceReadError):
        await venue.prices().candle_close(exchange, MARKET, FIRST_SEEN)


async def test_binance_mark_price_is_the_premium_index_one() -> None:
    premium = {"symbol": MARKET, "markPrice": "0.4701", "indexPrice": "0.4"}
    venue = Venue({"/fapi/v1/premiumIndex": (200, premium)})

    price = await venue.prices().mark_price("binance", MARKET)

    assert price == Decimal("0.4701")
    assert venue.only().url.params["symbol"] == MARKET


async def test_bybit_mark_price_is_the_ticker_one() -> None:
    venue = Venue(
        {
            "/v5/market/tickers": (
                200,
                {
                    "retCode": 0,
                    "retMsg": "OK",
                    "result": {
                        "category": "linear",
                        "list": [{"symbol": MARKET, "markPrice": "0.4702"}],
                    },
                },
            )
        }
    )

    assert await venue.prices().mark_price("bybit", MARKET) == Decimal("0.4702")


@pytest.mark.parametrize("exchange", ["binance", "bybit"])
async def test_a_failed_mark_read_is_a_read_error(exchange: str) -> None:
    venue = Venue({"/fapi/v1/premiumIndex": (500, {}), "/v5/market/tickers": (500, {})})

    with pytest.raises(ClosePriceReadError):
        await venue.prices().mark_price(exchange, MARKET)


async def test_an_exchange_nothing_serves_is_a_read_error_and_asks_nobody() -> None:
    venue = Venue({})

    with pytest.raises(ClosePriceReadError, match="pionex"):
        await venue.prices().candle_close("pionex", MARKET, FIRST_SEEN)
    with pytest.raises(ClosePriceReadError, match="pionex"):
        await venue.prices().mark_price("pionex", MARKET)

    assert venue.requests == []


OKX_INST = "STX-USDT-SWAP"
OKX_CANDLES = "/api/v5/market/mark-price-candles"
OKX_MARK = "/api/v5/public/mark-price"


def _okx_envelope(rows: list[Any]) -> dict[str, Any]:
    return {"code": "0", "msg": "", "data": rows}


def _okx_candle(close: str = "0.4633", start: int = MINUTE_MS) -> list[Any]:
    return [str(start), "0.46", "0.47", "0.459", close, "1"]


async def test_okx_candle_is_asked_in_okxs_spelling_and_its_close_read() -> None:
    """The reconciliation hands the bare ``STXUSDT``; OKX is asked ``STX-USDT-SWAP``.
    ``after`` is the minute's END: it returns records OLDER than it, newest first."""
    answer = _okx_envelope([_okx_candle("0.46330000")])
    venue = Venue({OKX_CANDLES: (200, answer)})

    price = await venue.prices().candle_close("okx", MARKET, FIRST_SEEN)

    assert price == Decimal("0.46330000")
    request = venue.only()
    assert dict(request.url.params) == {
        "instId": OKX_INST,
        "bar": "1m",
        "after": str(MINUTE_MS + 60_000),
        "limit": "1",
    }
    assert request.headers["User-Agent"] == "strategy-manager/1.0"
    assert not any(name.upper().startswith("OK-ACCESS") for name in request.headers)


async def test_an_okx_candle_of_another_minute_is_a_read_error() -> None:
    previous = _okx_envelope([_okx_candle(start=MINUTE_MS - 60_000)])
    venue = Venue({OKX_CANDLES: (200, previous)})

    with pytest.raises(ClosePriceReadError):
        await venue.prices().candle_close("okx", MARKET, FIRST_SEEN)


async def test_a_refusing_okx_is_a_read_error() -> None:
    venue = Venue({OKX_CANDLES: (429, {"code": "50011", "msg": "Too many requests", "data": []})})

    with pytest.raises(ClosePriceReadError):
        await venue.prices().candle_close("okx", MARKET, FIRST_SEEN)


async def test_okx_mark_price_is_the_public_swap_one() -> None:
    row = {"instType": "SWAP", "instId": OKX_INST, "markPx": "0.4703", "ts": "1"}
    venue = Venue({OKX_MARK: (200, _okx_envelope([row]))})

    assert await venue.prices().mark_price("okx", MARKET) == Decimal("0.4703")
    assert dict(venue.only().url.params) == {"instType": "SWAP", "instId": OKX_INST}


async def test_a_failed_okx_mark_read_is_a_read_error() -> None:
    venue = Venue({OKX_MARK: (500, {})})

    with pytest.raises(ClosePriceReadError):
        await venue.prices().mark_price("okx", MARKET)


async def test_okx_is_not_served_when_no_okx_host_is_given_and_asks_nobody() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    prices = PublicReconciledClosePrices(
        bybit_base_url=BASE,
        binance_base_url=BASE,
        timeout_seconds=5.0,
        transport=httpx.MockTransport(handle),
    )

    with pytest.raises(ClosePriceReadError, match="okx"):
        await prices.candle_close("okx", MARKET, FIRST_SEEN)
    with pytest.raises(ClosePriceReadError, match="okx"):
        await prices.mark_price("okx", MARKET)
    assert requests == []


BINGX_SYMBOL = "STX-USDT"
BINGX_CANDLES = "/openApi/swap/v1/market/markPriceKlines"
BINGX_MARK = "/openApi/swap/v2/quote/premiumIndex"


def _bingx_envelope(data: Any) -> dict[str, Any]:
    return {"code": 0, "msg": "", "data": data}


def _bingx_candle(close: str = "0.4633", start: int = MINUTE_MS) -> dict[str, Any]:
    return {
        "open": "0.46",
        "close": close,
        "high": "0.47",
        "low": "0.459",
        "volume": "0.00",
        "openTime": start,
        "closeTime": start,
    }


async def test_bingx_candle_is_asked_in_bingxs_spelling_for_the_minute_and_its_close_read() -> None:
    """The reconciliation hands the bare ``STXUSDT``; BingX is asked ``STX-USDT`` for the
    one minute, from its first to its last millisecond."""
    venue = Venue({BINGX_CANDLES: (200, _bingx_envelope([_bingx_candle("0.46330")]))})

    price = await venue.prices().candle_close("bingx", MARKET, FIRST_SEEN)

    assert price == Decimal("0.46330")
    request = venue.only()
    assert dict(request.url.params) == {
        "symbol": BINGX_SYMBOL,
        "interval": "1m",
        "startTime": str(MINUTE_MS),
        "endTime": str(MINUTE_MS + 59_999),
        "limit": "1",
    }
    assert request.headers["User-Agent"] == "strategy-manager/1.0"
    assert "X-BX-APIKEY" not in request.headers


async def test_a_bingx_candle_of_another_minute_is_a_read_error() -> None:
    previous = _bingx_envelope([_bingx_candle(start=MINUTE_MS - 60_000)])
    venue = Venue({BINGX_CANDLES: (200, previous)})

    with pytest.raises(ClosePriceReadError, match="bingx"):
        await venue.prices().candle_close("bingx", MARKET, FIRST_SEEN)


async def test_a_refusing_bingx_is_a_read_error() -> None:
    venue = Venue({BINGX_CANDLES: (200, {"code": 100410, "msg": "rate limited"})})

    with pytest.raises(ClosePriceReadError, match="bingx"):
        await venue.prices().candle_close("bingx", MARKET, FIRST_SEEN)


async def test_bingx_mark_price_is_the_public_premium_index_one() -> None:
    row = {"symbol": BINGX_SYMBOL, "markPrice": "0.4703"}
    venue = Venue({BINGX_MARK: (200, _bingx_envelope(row))})

    assert await venue.prices().mark_price("bingx", MARKET) == Decimal("0.4703")
    assert dict(venue.only().url.params) == {"symbol": BINGX_SYMBOL}


async def test_a_failed_bingx_mark_read_is_a_read_error() -> None:
    venue = Venue({BINGX_MARK: (500, {})})

    with pytest.raises(ClosePriceReadError, match="bingx"):
        await venue.prices().mark_price("bingx", MARKET)


async def test_bingx_is_not_served_when_no_bingx_host_is_given_and_asks_nobody() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    prices = PublicReconciledClosePrices(
        bybit_base_url=BASE,
        binance_base_url=BASE,
        okx_base_url=BASE,
        timeout_seconds=5.0,
        transport=httpx.MockTransport(handle),
    )

    with pytest.raises(ClosePriceReadError, match="bingx"):
        await prices.candle_close("bingx", MARKET, FIRST_SEEN)
    with pytest.raises(ClosePriceReadError, match="bingx"):
        await prices.mark_price("bingx", MARKET)
    assert requests == []
