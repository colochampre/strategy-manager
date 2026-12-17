"""Implements ``VenuePositionReaderPort`` over the BingX trade client.

``BingxTradeClient.positions()`` answers the WHOLE account in one ``user/positions`` call,
in the base coin, with the amount always positive and the side in ``positionSide`` (D6: a
one-way short reads ``SHORT`` with a positive ``positionAmt``, BX.5). This reader signs each
position by its side and translates a venue failure into the ONE exception ``ScanPools`` may
swallow per pool.

**The symbol is the market, not BingX's name for it.** ``ScanPools`` keys both sides by
``market_key`` (``SOLUSDT.P`` and ``SOLUSDT`` both become ``SOLUSDT``); BingX's ``SOL-USDT``
would survive that unchanged and never meet the ledger's row, so every BingX position would
read as unmatched. The reader therefore reports ``base + settlement currency`` (D9), the bare
form every other reader reports.

**A position this system does not open is still reported** (cross margin, one leg of a
hedged account): reconciliation exists to see what the ledger does not know about. The side
gives the sign, so the two legs of a hedged market net.
"""

import logging
from decimal import Decimal

from strategy_manager.reconciliation.application.ports import (
    PoolKey,
    VenuePositionReadError,
)
from strategy_manager.reconciliation.domain.positions import VenuePosition
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    SHORT,
    BingxPosition,
    BingxTradeClient,
)

logger = logging.getLogger(__name__)


class BingxVenuePositionReader:
    """Implements ``VenuePositionReaderPort`` for the BingX ``usdt-m`` pool."""

    exchange = "bingx"
    venues = frozenset({"usdt-m"})

    def __init__(self, client: BingxTradeClient) -> None:
        self._client = client

    async def open_positions(self, pool: PoolKey) -> list[VenuePosition]:
        _, _, settlement_currency = pool
        try:
            held = await self._client.positions()
            return _netted(held, settlement_currency)
        except BingxApiError as exc:
            raise VenuePositionReadError(
                f"BingX position read failed for pool {pool}: {exc}"
            ) from exc


def _netted(held: list[BingxPosition], settlement_currency: str) -> list[VenuePosition]:
    nets: dict[str, Decimal] = {}
    for position in held:
        base_coin, quote = _split(position.symbol)
        if quote != settlement_currency:
            # Another settlement currency is another pool, and this system serves USDT-M only.
            logger.warning(
                "BingX position on %s is outside the %s pool and is not read here",
                position.symbol,
                settlement_currency,
            )
            continue
        market = f"{base_coin}{settlement_currency}"
        signed = -position.amount if position.side == SHORT else position.amount
        nets[market] = nets.get(market, Decimal(0)) + signed
        if position.isolated is not True:
            logger.warning(
                "BingX %s is held on %s margin, which this system does not open",
                position.symbol,
                "cross" if position.isolated is False else "unknown",
            )
    return [VenuePosition(market, net) for market, net in nets.items()]


def _split(symbol: str) -> tuple[str, str]:
    """``SOL-USDT`` into base and quote. Any other shape cannot be put under a market, so it
    is refused loudly rather than reported under a name the ledger never matches."""
    parts = symbol.split("-")
    if len(parts) != 2 or not all(parts):  # noqa: PLR2004 -- BingX's BASE-QUOTE
        raise BingxApiError(f"BingX listed a position on {symbol!r}, which is not BASE-QUOTE")
    return parts[0], parts[1]
