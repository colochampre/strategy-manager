"""An in-memory ``FaultSignsPort`` for the unit tests of the use cases that route a
discrepancy by whether it carries a sign of a system fault (MT.5b)."""

from collections.abc import Collection, Sequence
from uuid import UUID

from strategy_manager.reconciliation.application.ports import DiscrepancyRecord


class FakeFaultSigns:
    """By default every row it is asked about carries a sign, which is what every row of
    the older tests was before MT.2; ``signs`` names the ones that do, and every other
    one does not. ``fail`` makes the read raise."""

    def __init__(self, signs: Collection[UUID] | None = None, fail: bool = False) -> None:
        self.sign_ids = None if signs is None else set(signs)
        self.fail = fail
        self.asked: list[list[UUID]] = []

    async def fault_signs(self, rows: Sequence[DiscrepancyRecord]) -> frozenset[UUID]:
        self.asked.append([row.id for row in rows])
        if self.fail:
            raise RuntimeError("the fault-sign read failed")
        return frozenset(
            row.id for row in rows if self.sign_ids is None or row.id in self.sign_ids
        )
