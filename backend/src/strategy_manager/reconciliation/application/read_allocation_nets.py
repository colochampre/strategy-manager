"""``ReadAllocationNets``: implements ``AllocationNetsPort`` (manual-trading MT.3).

The per-allocation nets of one market come from the very projection the scan
sums into a discrepancy's ``ledger_net_base`` -- ``LedgerSymbolPositionPort``,
real fills only, fee-adjusted by the pool's settlement currency -- merged across
the spellings the market wears by the scan's own ``ledger_by_market``. Nothing
here re-derives a net: a share of a close that did not come from the figures the
discrepancy was confirmed on would be a second opinion about the ledger.
"""

from collections.abc import Mapping
from decimal import Decimal
from uuid import UUID

from strategy_manager.reconciliation.application.ports import LedgerSymbolPositionPort, PoolKey
from strategy_manager.reconciliation.application.scan_pools import ledger_by_market


class ReadAllocationNets:
    """Implements ``reconciliation.application.ports.AllocationNetsPort``."""

    def __init__(self, positions: LedgerSymbolPositionPort) -> None:
        self._positions = positions

    async def nets_for(
        self, user_id: UUID, pool: PoolKey, market: str
    ) -> Mapping[UUID, Decimal]:
        merged = ledger_by_market(await self._positions.net_positions_by_symbol(user_id, pool))
        position = merged.get(market)
        if position is None:
            return {}
        return {a.allocation_id: a.net_base for a in position.open_allocations}
