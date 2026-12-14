"""Implements ``VenuePositionReaderPort`` over the OKX trade client.

``OkxTradeClient.positions`` answers the WHOLE account in one ``account/positions``
call, in signed CONTRACTS. This reader puts each back in the base coin through its
instrument (``ctVal``: STX is 10 STX, BTC 0.01 BTC), because the ledger and the scan
count base units on every venue, and translates a transport failure into the ONE
exception ``ScanPools`` may swallow per pool.

**The symbol is the market, not OKX's name for it.** ``ScanPools`` keys both sides by
``market_key`` (``STXUSDT.P`` and ``STXUSDT`` both become ``STXUSDT``); a venue
spelling ``STX-USDT-SWAP`` would survive that unchanged and never meet the ledger's
row, so every OKX position would read as unmatched. The reader therefore reports
``base + settlement currency``, the bare form Bybit reports.

**A position this system does not open is still reported** (cross margin, one leg of a
hedged account), as Bybit reports whatever it holds: reconciliation exists to see what
the ledger does not know about. Hedge mode lists ``pos`` positive on both legs, so
the side gives the sign and the legs of one market net.
"""

import logging
from decimal import Decimal

from strategy_manager.reconciliation.application.ports import (
    PoolKey,
    VenuePositionReadError,
)
from strategy_manager.reconciliation.domain.positions import VenuePosition
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument
from strategy_manager.shared.infrastructure.okx.trade_client import (
    NET,
    OkxHeldPosition,
    OkxTradeClient,
)

logger = logging.getLogger(__name__)

_SHORT = "short"


class OkxVenuePositionReader:
    """Implements ``VenuePositionReaderPort`` for the OKX ``usdt-m`` pool."""

    exchange = "okx"
    venues = frozenset({"usdt-m"})

    def __init__(self, client: OkxTradeClient) -> None:
        self._client = client

    async def open_positions(self, pool: PoolKey) -> list[VenuePosition]:
        _, _, settlement_currency = pool
        try:
            held = await self._client.positions()
            return await self._in_base(held, settlement_currency)
        except OkxApiError as exc:
            # A refused instrument is an ``OkxApiError`` too: without its contract
            # value the position cannot be put in base, and guessing would make a
            # real position look like another size.
            raise VenuePositionReadError(
                f"OKX position read failed for pool {pool}: {exc}"
            ) from exc

    async def _in_base(
        self, held: list[OkxHeldPosition], settlement_currency: str
    ) -> list[VenuePosition]:
        instruments: dict[str, OkxInstrument] = {}
        nets: dict[str, Decimal] = {}
        for entry in held:
            base_coin, quote, _ = _split(entry.inst_id)
            if quote != settlement_currency:
                # Another settlement currency is another pool; this system serves
                # USDT-M only, so there is no instrument rule to read for it.
                logger.warning(
                    "OKX position on %s is outside the %s pool and is not read here",
                    entry.inst_id,
                    settlement_currency,
                )
                continue
            if entry.inst_id not in instruments:
                instruments[entry.inst_id] = await self._client.instrument(entry.inst_id)
            contracts = _signed(entry)
            market = f"{base_coin}{settlement_currency}"
            nets[market] = nets.get(market, Decimal(0)) + instruments[entry.inst_id].base_for(
                contracts
            )
            if not entry.position.is_isolated_net:
                logger.warning(
                    "OKX %s is held on %s margin in %s mode, which this system does not open",
                    entry.inst_id,
                    entry.position.margin_mode or "unknown",
                    entry.position.position_side or "unknown",
                )
        return [VenuePosition(market, net) for market, net in nets.items()]


def _split(inst_id: str) -> tuple[str, str, str]:
    """``STX-USDT-SWAP`` into base, quote and kind; a shape that is not three parts
    cannot be put under a market, so it is refused loudly."""
    parts = inst_id.split("-")
    if len(parts) != 3 or not all(parts):  # noqa: PLR2004 -- OKX's BASE-QUOTE-SWAP
        raise OkxApiError(f"OKX listed a position on {inst_id!r}, which is not BASE-QUOTE-SWAP")
    return parts[0], parts[1], parts[2]


def _signed(entry: OkxHeldPosition) -> Decimal:
    """Net mode already signs ``pos``; a hedged leg is positive and its side signs it."""
    contracts = entry.position.contracts
    if entry.position.position_side == NET:
        return contracts
    return -abs(contracts) if entry.position.position_side == _SHORT else abs(contracts)
