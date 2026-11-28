"""``ReadAllocationNets``: the per-allocation nets a shared close is split by
(manual-trading MT.3). The ledger's own projection is a fake here; the real one
is exercised against PostgreSQL by the shared-close integration tests."""

from decimal import Decimal
from uuid import UUID, uuid4

from strategy_manager.reconciliation.application.ports import PoolKey
from strategy_manager.reconciliation.application.read_allocation_nets import ReadAllocationNets
from strategy_manager.reconciliation.domain.positions import LedgerPosition, OpenAllocation

POOL: PoolKey = ("bybit", "usdt-m", "USDT")


class _Positions:
    def __init__(self, positions: list[LedgerPosition]) -> None:
        self.positions = positions
        self.asked: list[tuple[UUID, PoolKey]] = []

    async def net_positions_by_symbol(self, user_id: UUID, pool: PoolKey) -> list[LedgerPosition]:
        self.asked.append((user_id, pool))
        return self.positions


async def test_the_nets_of_one_market_are_read_for_the_users_own_pool() -> None:
    first, second, other_market = uuid4(), uuid4(), uuid4()
    user = uuid4()
    positions = _Positions(
        [
            LedgerPosition(
                "STXUSDT.P",
                (
                    OpenAllocation(first, Decimal("0.3")),
                    OpenAllocation(second, Decimal("0.6")),
                ),
            ),
            LedgerPosition("SOLUSDT.P", (OpenAllocation(other_market, Decimal("9")),)),
        ]
    )

    nets = await ReadAllocationNets(positions).nets_for(user, POOL, "STXUSDT")

    assert nets == {first: Decimal("0.3"), second: Decimal("0.6")}
    assert positions.asked == [(user, POOL)]


async def test_an_allocation_held_under_two_spellings_is_one_net_and_a_closed_one_is_gone() -> None:
    held, closed = uuid4(), uuid4()
    positions = _Positions(
        [
            LedgerPosition(
                "STXUSDT.P",
                (OpenAllocation(held, Decimal("0.5")), OpenAllocation(closed, Decimal("0.2"))),
            ),
            LedgerPosition(
                "STXUSDT",
                (OpenAllocation(held, Decimal("0.25")), OpenAllocation(closed, Decimal("-0.2"))),
            ),
        ]
    )

    nets = await ReadAllocationNets(positions).nets_for(uuid4(), POOL, "STXUSDT")

    assert nets == {held: Decimal("0.75")}


async def test_a_market_the_ledger_does_not_hold_has_no_nets() -> None:
    nets = await ReadAllocationNets(_Positions([])).nets_for(uuid4(), POOL, "STXUSDT")

    assert nets == {}
