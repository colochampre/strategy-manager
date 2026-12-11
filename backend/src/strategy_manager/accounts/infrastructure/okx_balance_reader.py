"""Implements ``ExchangeBalanceReaderPort`` over the read-only OKX client.

**One balance per currency, as on Bybit.** In futures mode (``acctLv`` 2) one
trading account stands behind every product, so two pools over one settlement
currency would be two views of one pot and could reserve the same money twice.
They are refused here, where the two pools are first seen together.

``total`` is ``cashBal`` and ``available`` is ``availBal``. Which of them drops
when an isolated position holds margin was not observed by the read-only probe
(nothing was open); the first real round trip (OKX.6) checks it.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from strategy_manager.accounts.application.ports import PoolBalanceReading, PoolKey
from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.okx.read_client import OkxCurrencyBalance


class OkxBalanceSource(Protocol):
    async def balances(self, currencies: Sequence[str]) -> list[OkxCurrencyBalance]: ...


class OkxBalanceReader:
    """Reads the trading-account balances backing the configured pools, in one call."""

    def __init__(self, client: OkxBalanceSource, clock: ClockPort) -> None:
        self._client = client
        self._clock = clock

    async def read(self, pools: Sequence[PoolKey]) -> list[PoolBalanceReading]:
        _assert_one_pool_per_currency(pools)

        currencies = list(dict.fromkeys(currency.upper() for _, _, currency in pools))
        by_ccy = {
            balance.ccy.upper(): balance for balance in await self._client.balances(currencies)
        }
        observed_at = self._clock.now()

        readings = []
        for exchange, venue, currency in pools:
            balance = by_ccy.get(currency.upper())
            readings.append(
                PoolBalanceReading(
                    exchange=exchange,
                    venue=venue,
                    settlement_currency=currency,
                    total=Decimal(0) if balance is None else max(balance.cash_balance, Decimal(0)),
                    available=Decimal(0) if balance is None else max(balance.available, Decimal(0)),
                    observed_at=observed_at,
                )
            )
        return readings


def _assert_one_pool_per_currency(pools: Sequence[PoolKey]) -> None:
    seen: dict[str, str] = {}
    for _exchange, venue, currency in pools:
        first = seen.get(currency.upper())
        if first is not None:
            raise InvariantViolation(
                f"pools {first}/{currency} and {venue}/{currency} both read OKX's trading "
                "account, which is one pot in futures mode. Two pools over it would let "
                "the same money be reserved twice. Enable exactly one pool per settlement "
                "currency on OKX (CLAUDE.md rule 5)."
            )
        seen[currency.upper()] = venue
