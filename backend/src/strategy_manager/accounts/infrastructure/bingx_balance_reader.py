"""Implements ``ExchangeBalanceReaderPort`` over the read-only BingX client.

**The perpetual wallet only.** BingX keeps perpetual money in its own wallet,
apart from spot (probe BX.1): a deposit that lands elsewhere is invisible here
until it is moved, as on Bybit. The balance read is that wallet's, so a pool on
any venue but ``usdt-m`` would be sized from money it cannot trade with; it is
refused before any read.

``total`` is the wallet ``balance`` and ``available`` is ``availableMargin``.
How ``availableMargin`` drops while an isolated position holds margin was not
observed by the read-only probe (nothing was open); the write probe checks it.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Final, Protocol

from strategy_manager.accounts.application.ports import PoolBalanceReading, PoolKey
from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.domain.money import Venue
from strategy_manager.shared.infrastructure.bingx.read_client import BingxCurrencyBalance

_PERPETUAL_VENUE: Final = Venue.USDT_M.value


class BingxBalanceSource(Protocol):
    async def balances(self) -> list[BingxCurrencyBalance]: ...


class BingxBalanceReader:
    """Reads the perpetual-wallet balances backing the configured pools, in one call."""

    def __init__(self, client: BingxBalanceSource, clock: ClockPort) -> None:
        self._client = client
        self._clock = clock

    async def read(self, pools: Sequence[PoolKey]) -> list[PoolBalanceReading]:
        _assert_perpetual_pools(pools)

        by_asset = {balance.asset.upper(): balance for balance in await self._client.balances()}
        observed_at = self._clock.now()

        readings = []
        for exchange, venue, currency in pools:
            balance = by_asset.get(currency.upper())
            readings.append(
                PoolBalanceReading(
                    exchange=exchange,
                    venue=venue,
                    settlement_currency=currency,
                    total=Decimal(0) if balance is None else max(balance.balance, Decimal(0)),
                    available=Decimal(0) if balance is None else max(balance.available, Decimal(0)),
                    observed_at=observed_at,
                )
            )
        return readings


def _assert_perpetual_pools(pools: Sequence[PoolKey]) -> None:
    for _exchange, venue, currency in pools:
        if venue != _PERPETUAL_VENUE:
            raise InvariantViolation(
                f"pool {venue}/{currency} cannot be read on BingX: the balance read is the "
                f"perpetual wallet's, which backs {_PERPETUAL_VENUE} only. Enable the "
                f"{_PERPETUAL_VENUE} pool instead (CLAUDE.md rule 5)."
            )
