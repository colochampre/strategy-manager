"""Sizing a capital pool from BingX's perpetual wallet.

BingX keeps perpetual money apart from spot (probe BX.1), and the balance read
is the perpetual wallet's, so a pool on any other venue would be sized from
money it cannot use and is refused.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from strategy_manager.accounts.infrastructure.bingx_balance_reader import BingxBalanceReader
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.bingx.read_client import BingxCurrencyBalance

FROZEN_NOW = datetime(2026, 12, 15, 18, 0, 0, tzinfo=UTC)


class FrozenClock:
    def now(self) -> datetime:
        return FROZEN_NOW


class FakeClient:
    def __init__(self, balances: Sequence[BingxCurrencyBalance]) -> None:
        self.reads = 0
        self._balances = list(balances)

    async def balances(self) -> list[BingxCurrencyBalance]:
        self.reads += 1
        return self._balances


def _coin(asset: str, balance: str, available: str) -> BingxCurrencyBalance:
    return BingxCurrencyBalance(asset=asset, balance=Decimal(balance), available=Decimal(available))


async def test_the_pool_reads_the_balance_as_total_and_the_available_margin_as_available() -> None:
    client = FakeClient([_coin("USDC", "99", "99"), _coin("USDT", "25.5", "20.25")])

    [reading] = await BingxBalanceReader(client, FrozenClock()).read([("bingx", "usdt-m", "USDT")])

    assert (reading.exchange, reading.venue, reading.settlement_currency) == (
        "bingx",
        "usdt-m",
        "USDT",
    )
    assert reading.total == Decimal("25.5")
    assert reading.available == Decimal("20.25")
    assert reading.observed_at == FROZEN_NOW
    assert client.reads == 1


async def test_a_coin_the_wallet_does_not_list_reads_as_zero() -> None:
    [reading] = await BingxBalanceReader(FakeClient([]), FrozenClock()).read(
        [("bingx", "usdt-m", "USDT")]
    )

    assert (reading.total, reading.available) == (Decimal(0), Decimal(0))


async def test_negative_figures_are_floored_at_zero() -> None:
    client = FakeClient([_coin("USDT", "-1", "-0.5")])

    [reading] = await BingxBalanceReader(client, FrozenClock()).read([("bingx", "usdt-m", "USDT")])

    assert (reading.total, reading.available) == (Decimal(0), Decimal(0))


@pytest.mark.parametrize("venue", ["spot", "coin-m"])
async def test_a_pool_outside_the_perpetual_wallet_is_refused_before_any_read(
    venue: str,
) -> None:
    client = FakeClient([_coin("USDT", "25.5", "20.25")])

    with pytest.raises(InvariantViolation, match="perpetual wallet"):
        await BingxBalanceReader(client, FrozenClock()).read([("bingx", venue, "USDT")])
    assert client.reads == 0
