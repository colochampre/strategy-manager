"""An in-memory ``TouchedMarketsPort`` for the unit tests of the use cases that
route a discrepancy by whether the system ever touched its market (MT.2)."""

from collections.abc import Collection, Sequence
from uuid import UUID

from strategy_manager.reconciliation.application.ports import DiscrepancyRecord


class FakeTouched:
    """By default every row it is asked about is on a market the system touched,
    which is what every row of the older tests was before MT.2; ``touched`` names
    the ones that are, and every other one is not. ``fail`` makes the read raise."""

    def __init__(self, touched: Collection[UUID] | None = None, fail: bool = False) -> None:
        self.touched_ids = None if touched is None else set(touched)
        self.fail = fail
        self.asked: list[list[UUID]] = []

    async def touched(self, rows: Sequence[DiscrepancyRecord]) -> frozenset[UUID]:
        self.asked.append([row.id for row in rows])
        if self.fail:
            raise RuntimeError("the touched read failed")
        return frozenset(
            row.id for row in rows if self.touched_ids is None or row.id in self.touched_ids
        )
