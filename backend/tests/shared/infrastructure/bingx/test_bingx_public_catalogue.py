"""Which BingX perpetuals a strategy may trade (D10), read without a key.

"Available" means the order path would open it: ``BingxContract.assert_can_open`` is the
one filter, so the catalogue and the adapter can never disagree. ``SOL-USDT`` is answered as
``SOLUSDT``, the bare form the other venues list and a strategy's ``SOLUSDT.P`` matches.
"""

import logging
from collections.abc import Mapping
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.public_catalogue import BingxPublicCatalogue


def _row(symbol: str = "SOL-USDT", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "symbol": symbol,
        "currency": "USDT",
        "status": 1,
        "apiStateOpen": "true",
        "quantityPrecision": 2,
        "pricePrecision": 3,
        "tradeMinQuantity": 0.04,
        "tradeMinUSDT": 2,
    }
    row.update(overrides)
    return row


class FakePublicTransport:
    def __init__(self, answer: Any) -> None:
        self._answer = answer
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        self.calls.append((path, dict(params or {})))
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def _catalogue(answer: Any) -> tuple[BingxPublicCatalogue, FakePublicTransport]:
    transport = FakePublicTransport(answer)
    return BingxPublicCatalogue(transport, monotonic=lambda: 0.0), transport  # type: ignore[arg-type]


async def test_the_whole_listing_is_read_once_and_answered_in_the_bare_spelling() -> None:
    catalogue, transport = _catalogue([_row("SOL-USDT"), _row("BTC-USDT")])

    pairs = await catalogue.tradable_perpetuals("USDT")

    assert transport.calls == [("/openApi/swap/v2/quote/contracts", {})]
    assert pairs == ("SOLUSDT", "BTCUSDT")


@pytest.mark.parametrize(
    "refused",
    [
        _row("SOL-USDC", currency="USDC"),
        _row("XYZ-USDT", status=25),
        _row("ABC-USDT", apiStateOpen="false"),
    ],
)
async def test_a_contract_the_order_path_would_not_open_is_not_offered(
    refused: dict[str, Any],
) -> None:
    catalogue, _ = _catalogue([_row("SOL-USDT"), refused])

    assert await catalogue.tradable_perpetuals("USDT") == ("SOLUSDT",)


async def test_an_unreadable_row_is_skipped_with_one_warning_naming_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = _row("BAD-USDT")
    del broken["quantityPrecision"]
    catalogue, _ = _catalogue([_row("SOL-USDT"), broken, "not a row"])

    with caplog.at_level(logging.WARNING):
        pairs = await catalogue.tradable_perpetuals("USDT")

    assert pairs == ("SOLUSDT",)
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "BAD-USDT" in warnings[0].getMessage()


async def test_a_symbol_that_is_not_base_dash_usdt_is_skipped_never_renamed() -> None:
    catalogue, _ = _catalogue([_row("SOL-USDT"), _row("SOLUSDT"), _row("-USDT")])

    assert await catalogue.tradable_perpetuals("USDT") == ("SOLUSDT",)


async def test_another_settlement_currency_has_no_pairs() -> None:
    catalogue, _ = _catalogue([_row("SOL-USDT")])

    assert await catalogue.tradable_perpetuals("USDC") == ()


async def test_a_listing_with_no_served_pair_is_unreadable_never_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the filter stopped matching the venue, an empty answer would hide every pair from
    every user without a word."""
    catalogue, _ = _catalogue([_row("SOL-USDC", currency="USDC"), _row("XYZ-USDT", status=25)])

    with caplog.at_level(logging.ERROR), pytest.raises(BingxApiError, match="no served"):
        await catalogue.tradable_perpetuals("USDT")

    assert any(record.levelno == logging.ERROR for record in caplog.records)


async def test_an_empty_listing_is_no_pairs() -> None:
    catalogue, _ = _catalogue([])

    assert await catalogue.tradable_perpetuals("USDT") == ()


async def test_an_answer_that_is_not_a_list_is_an_error() -> None:
    catalogue, _ = _catalogue({"symbol": "SOL-USDT"})

    with pytest.raises(BingxApiError):
        await catalogue.tradable_perpetuals("USDT")


async def test_a_venue_failure_is_raised_as_the_venues_error() -> None:
    catalogue, _ = _catalogue(BingxApiError("GET /openApi/swap/v2/quote/contracts: HTTP 503"))

    with pytest.raises(BingxApiError, match="503"):
        await catalogue.tradable_perpetuals("USDT")
