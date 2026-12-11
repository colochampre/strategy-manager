"""Sizing a capital pool from OKX's trading account.

In futures mode one trading account stands behind every product, so OKX has one
USDT pool, as Bybit does, and two pools over one currency are refused.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from strategy_manager.accounts.infrastructure.okx_balance_reader import OkxBalanceReader
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.okx.read_client import OkxCurrencyBalance

FROZEN_NOW = datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC)


class FrozenClock:
    def now(self) -> datetime:
        return FROZEN_NOW


class FakeClient:
    def __init__(self, balances: Sequence[OkxCurrencyBalance]) -> None:
        self.asked: list[list[str]] = []
        self._balances = list(balances)

    async def balances(self, currencies: Sequence[str]) -> list[OkxCurrencyBalance]:
        self.asked.append(list(currencies))
        return self._balances


def _usdt(cash: str, avail: str) -> OkxCurrencyBalance:
    return OkxCurrencyBalance(ccy="USDT", cash_balance=Decimal(cash), available=Decimal(avail))


async def test_the_pool_reads_cash_as_total_and_avail_bal_as_available() -> None:
    client = FakeClient([_usdt("7.5", "2.25")])

    [reading] = await OkxBalanceReader(client, FrozenClock()).read([("okx", "usdt-m", "USDT")])

    assert (reading.exchange, reading.venue, reading.settlement_currency) == (
        "okx",
        "usdt-m",
        "USDT",
    )
    assert reading.total == Decimal("7.5")
    assert reading.available == Decimal("2.25")
    assert reading.observed_at == FROZEN_NOW
    assert client.asked == [["USDT"]]


async def test_a_currency_the_account_does_not_hold_reads_as_zero() -> None:
    [reading] = await OkxBalanceReader(FakeClient([]), FrozenClock()).read(
        [("okx", "usdt-m", "USDT")]
    )

    assert (reading.total, reading.available) == (Decimal(0), Decimal(0))


async def test_negative_figures_are_floored_at_zero() -> None:
    [reading] = await OkxBalanceReader(FakeClient([_usdt("-1", "-0.5")]), FrozenClock()).read(
        [("okx", "usdt-m", "USDT")]
    )

    assert (reading.total, reading.available) == (Decimal(0), Decimal(0))


async def test_two_pools_over_one_currency_are_refused_before_any_read() -> None:
    client = FakeClient([_usdt("7.5", "2.25")])

    with pytest.raises(InvariantViolation, match="one pot"):
        await OkxBalanceReader(client, FrozenClock()).read(
            [("okx", "spot", "USDT"), ("okx", "usdt-m", "USDT")]
        )
    assert client.asked == []
