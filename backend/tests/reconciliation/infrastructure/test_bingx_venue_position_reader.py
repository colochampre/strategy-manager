"""``BingxVenuePositionReader``: the whole account's positions, signed by their side and
reported under the bare market key reconciliation compares.

BingX names the market ``SOL-USDT``; the ledger keeps ``SOLUSDT`` (from the alert's
``SOLUSDT.P``). The reader is the boundary between the two, so every test reads BingX's
spelling in and asserts the bare one out.
"""

import logging
from decimal import Decimal

import pytest

from strategy_manager.reconciliation.application.ports import VenuePositionReadError
from strategy_manager.reconciliation.domain.positions import VenuePosition
from strategy_manager.reconciliation.infrastructure.bingx_venue_position_reader import (
    BingxVenuePositionReader,
)
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.trade_client import BingxPosition

POOL = ("bingx", "usdt-m", "USDT")


def _held(
    symbol: str = "SOL-USDT",
    side: str = "SHORT",
    amount: str = "0.05",
    *,
    isolated: bool | None = True,
) -> BingxPosition:
    return BingxPosition(
        symbol=symbol,
        side=side,
        amount=Decimal(amount),
        isolated=isolated,
        leverage=Decimal(2),
    )


class FakeBingxClient:
    def __init__(
        self, held: list[BingxPosition] | None = None, raises: Exception | None = None
    ) -> None:
        self._held = held or []
        self._raises = raises
        self.calls: list[str | None] = []

    async def positions(self, symbol: str | None = None) -> list[BingxPosition]:
        self.calls.append(symbol)
        if self._raises is not None:
            raise self._raises
        return self._held


def _reader(client: FakeBingxClient) -> BingxVenuePositionReader:
    return BingxVenuePositionReader(client)  # type: ignore[arg-type]


def test_it_serves_the_bingx_usdt_m_pool() -> None:
    assert BingxVenuePositionReader.exchange == "bingx"
    assert BingxVenuePositionReader.venues == frozenset({"usdt-m"})


async def test_the_whole_account_is_read_once_and_reported_under_the_bare_market() -> None:
    client = FakeBingxClient(
        [_held("SOL-USDT", "SHORT", "0.05"), _held("BTC-USDT", "LONG", "0.002")]
    )

    positions = await _reader(client).open_positions(POOL)

    assert client.calls == [None]
    assert positions == [
        VenuePosition("SOLUSDT", Decimal("-0.05")),
        VenuePosition("BTCUSDT", Decimal("0.002")),
    ]


async def test_a_short_is_negative_although_bingx_reports_its_amount_positive() -> None:
    """D6: a one-way short reads ``SHORT`` with a positive amount (BX.5); the side signs it."""
    positions = await _reader(FakeBingxClient([_held(side="SHORT", amount="3")])).open_positions(
        POOL
    )

    assert positions == [VenuePosition("SOLUSDT", Decimal("-3"))]


async def test_the_two_legs_of_a_hedged_market_net() -> None:
    client = FakeBingxClient([_held(side="LONG", amount="5"), _held(side="SHORT", amount="2")])

    positions = await _reader(client).open_positions(POOL)

    assert positions == [VenuePosition("SOLUSDT", Decimal("3"))]


async def test_a_position_this_system_does_not_open_is_still_reported_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reconciliation exists to see what the ledger does not know: a cross-margin position is
    reported like any other, and the log names it."""
    client = FakeBingxClient([_held(isolated=False)])

    with caplog.at_level(logging.WARNING):
        positions = await _reader(client).open_positions(POOL)

    assert positions == [VenuePosition("SOLUSDT", Decimal("-0.05"))]
    assert "SOL-USDT" in caplog.text
    assert "cross" in caplog.text


async def test_a_position_of_another_settlement_currency_is_left_to_its_own_pool(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeBingxClient([_held("SOL-USDC", "LONG", "1"), _held("SOL-USDT", "LONG", "2")])

    with caplog.at_level(logging.WARNING):
        positions = await _reader(client).open_positions(POOL)

    assert positions == [VenuePosition("SOLUSDT", Decimal("2"))]
    assert "SOL-USDC" in caplog.text


@pytest.mark.parametrize("symbol", ["SOLUSDT", "SOL-USDT-SWAP", "-USDT", ""])
async def test_a_symbol_that_is_not_base_dash_quote_fails_the_read(symbol: str) -> None:
    # Put under the wrong market, a real position would read as unmatched or as another's.
    with pytest.raises(VenuePositionReadError):
        await _reader(FakeBingxClient([_held(symbol)])).open_positions(POOL)


async def test_a_venue_failure_is_the_one_error_the_scan_may_swallow() -> None:
    client = FakeBingxClient(raises=BingxApiError("GET /openApi/swap/v2/user/positions: 500"))

    with pytest.raises(VenuePositionReadError, match="BingX"):
        await _reader(client).open_positions(POOL)
