"""``SqlAlchemyProposalCoverage``: implements ``reconciliation.application.ports
.ProposalCoveragePort`` (manual-trading MT.5a).

Which discrepancies a booking proposal already covers, so the system's own reconciled close
never competes with the booking of real venue fills:

* a PENDING proposal covers its discrepancy: the automatic step is about to approve (or
  refuse) it;
* an APPROVED proposal covers it only while the row still shows the very observation the
  proposal froze (kind and both nets, by ``Decimal`` value, the rule ``AttentionGroup.BOOKED``
  reads): it is booked and waits for the next scan to resolve the row. An APPROVED proposal
  of an observation the row has since moved away from covers nothing.

One statement for the whole set, however many rows. Read-only.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.reconciliation.application.ports import DiscrepancyRecord
from strategy_manager.reconciliation.infrastructure.models import BookingProposalRow

_PENDING = "PENDING"
_APPROVED = "APPROVED"


class SqlAlchemyProposalCoverage:
    """Implements ``ProposalCoveragePort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def covered(self, rows: Sequence[DiscrepancyRecord]) -> frozenset[UUID]:
        if not rows:
            return frozenset()
        by_id = {row.id: row for row in rows}
        result = await self._session.execute(
            select(
                BookingProposalRow.discrepancy_id,
                BookingProposalRow.state,
                BookingProposalRow.kind,
                BookingProposalRow.observed_venue_net_base,
                BookingProposalRow.observed_ledger_net_base,
            ).where(
                BookingProposalRow.discrepancy_id.in_(list(by_id)),
                BookingProposalRow.state.in_([_PENDING, _APPROVED]),
            )
        )
        covered: set[UUID] = set()
        for discrepancy_id, state, kind, venue_net, ledger_net in result.all():
            row = by_id[discrepancy_id]
            if state == _PENDING or (
                row.kind.value == kind
                and row.venue_net_base == venue_net
                and row.ledger_net_base == ledger_net
            ):
                covered.add(discrepancy_id)
        return frozenset(covered)
