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
