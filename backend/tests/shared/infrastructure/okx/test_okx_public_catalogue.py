"""The OKX perpetual listing read WITHOUT a key: which pairs a pool may name.

Driven over ``httpx.MockTransport``: no network, no credential. The listing is the
live shape of ``GET /api/v5/public/instruments?instType=SWAP`` (probe OKX.1): the
catalogue serves exactly what ``OkxInstrument`` serves, and answers in the bare
spelling the other venues answer in (``STXUSDT``), not OKX's own ``STX-USDT-SWAP``.
"""

import json
import logging
from typing import Any

import httpx
import pytest

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.http import USER_AGENT, okx_http_client
from strategy_manager.shared.infrastructure.okx.public_catalogue import (
    INSTRUMENTS_PATH,
    OkxPublicCatalogue,
)
from strategy_manager.shared.infrastructure.okx.transport import OkxPublicTransport

LOGGER_NAME = "strategy_manager.shared.infrastructure.okx.public_catalogue"


def _row(inst_id: str = "STX-USDT-SWAP", **overrides: Any) -> dict[str, Any]:
    base = inst_id.split("-")[0]
    row: dict[str, Any] = {
        "instId": inst_id,
        "instType": "SWAP",
        "ctType": "linear",
        "settleCcy": "USDT",
        "ctValCcy": base,
        "ctVal": "10",
        "lotSz": "1",
        "minSz": "1",
        "tickSz": "0.0001",
        "maxMktSz": "5000",
        "state": "live",
    }
    row.update(overrides)
    return row


def _envelope(rows: list[Any]) -> dict[str, Any]:
    return {"code": "0", "msg": "", "data": rows}


class Venue:
    def __init__(self, body: Any, status: int = 200) -> None:
        self.body = body
        self.status = status
        self.requests: list[httpx.Request] = []

    def catalogue(self) -> OkxPublicCatalogue:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(self.status, content=json.dumps(self.body))

        http = okx_http_client(
            base_url="https://venue.invalid",
            timeout_seconds=5.0,
            transport=httpx.MockTransport(handle),
        )
        return OkxPublicCatalogue(OkxPublicTransport(http))


async def test_the_request_is_an_unsigned_get_of_the_swap_listing_with_the_user_agent() -> None:
    venue = Venue(_envelope([_row()]))

    await venue.catalogue().tradable_perpetuals("USDT")

    (request,) = venue.requests
    assert request.method == "GET"
    assert request.url.path == INSTRUMENTS_PATH == "/api/v5/public/instruments"
    assert dict(request.url.params) == {"instType": "SWAP"}
    assert request.headers["User-Agent"] == USER_AGENT
    assert not any(name.upper().startswith("OK-ACCESS") for name in request.headers)


async def test_a_pair_is_answered_in_the_bare_spelling_every_source_uses() -> None:
    venue = Venue(_envelope([_row("STX-USDT-SWAP"), _row("BTC-USDT-SWAP", ctVal="0.01")]))

    pairs = await venue.catalogue().tradable_perpetuals("USDT")

    assert pairs == ("STXUSDT", "BTCUSDT")


async def test_only_what_the_order_path_serves_is_listed() -> None:
    venue = Venue(
        _envelope(
            [
                _row("STX-USDT-SWAP"),
                _row("BTC-USD-SWAP", ctType="inverse", settleCcy="BTC", ctValCcy="USD"),
                _row("ETH-USDC-SWAP", settleCcy="USDC"),
                _row("XYZ-USDT-SWAP", state="suspend"),
                _row("BAD-USDT-SWAP", ctValCcy="USDT"),
            ]
        )
    )

    assert await venue.catalogue().tradable_perpetuals("USDT") == ("STXUSDT",)


async def test_another_settlement_currency_has_no_pairs() -> None:
    venue = Venue(_envelope([_row()]))

    assert await venue.catalogue().tradable_perpetuals("USDC") == ()


async def test_a_malformed_entry_is_skipped_and_named_in_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    venue = Venue(_envelope([_row("STX-USDT-SWAP"), _row("BAD-USDT-SWAP", lotSz="oops")]))

    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        pairs = await venue.catalogue().tradable_perpetuals("USDT")

    assert pairs == ("STXUSDT",)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "BAD-USDT-SWAP" in warnings[0].getMessage()


async def test_a_non_empty_listing_with_no_served_pair_raises_and_logs_one_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    venue = Venue(_envelope([_row("STX-USDT-SWAP", ctType="inverse")]))

    with (
        caplog.at_level(logging.ERROR, logger=LOGGER_NAME),
        pytest.raises(OkxApiError, match="no served"),
    ):
        await venue.catalogue().tradable_perpetuals("USDT")

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "inverse" in errors[0].getMessage()


async def test_an_empty_listing_is_an_empty_answer() -> None:
    assert await Venue(_envelope([])).catalogue().tradable_perpetuals("USDT") == ()


async def test_a_refusal_keeps_okxs_code() -> None:
    venue = Venue({"code": "50011", "msg": "Too many requests", "data": []}, status=429)

    with pytest.raises(OkxApiError) as caught:
        await venue.catalogue().tradable_perpetuals("USDT")

    assert caught.value.code == "50011"
    assert caught.value.http_status == 429


async def test_a_listing_that_is_not_the_envelope_raises() -> None:
    venue = Venue({"unexpected": True})

    with pytest.raises(OkxApiError):
        await venue.catalogue().tradable_perpetuals("USDT")


async def test_one_read_logs_one_info_with_the_counts(caplog: pytest.LogCaptureFixture) -> None:
    venue = Venue(_envelope([_row("STX-USDT-SWAP"), _row("ETH-USDC-SWAP", settleCcy="USDC")]))

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        await venue.catalogue().tradable_perpetuals("USDT")

    infos = [r for r in caplog.records if r.levelno == logging.INFO]
    assert len(infos) == 1
    assert "listed=2" in infos[0].getMessage()
    assert "available=1" in infos[0].getMessage()
