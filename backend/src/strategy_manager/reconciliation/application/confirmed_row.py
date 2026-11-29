"""One way to build the ``ConfirmedRow`` the ``needs_owner`` rule reads, shared
by ``AnnounceNeedsOwner`` (the worker's alert) and ``ReadConfirmed`` (the
panel's route), so the alert and the view can never sort the same row two
ways (design.md PR 15 addendum § D).

``fault_sign`` is the one input the row itself does not carry (manual-trading
MT.5b): whether the row carries a sign of a system fault. It is asked of
``FaultSignsPort`` once per read, for the rows that need it only.
"""

from collections.abc import Sequence
from uuid import UUID

from strategy_manager.reconciliation.application.ports import (
    DiscrepancyRecord,
    FaultSignsPort,
)
from strategy_manager.reconciliation.domain.attention import (
    NEVER_BOOKABLE_KINDS,
    ConfirmedRow,
    is_user_only,
)
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyStatus, Observation
from strategy_manager.reconciliation.domain.reconciled_close import is_reconciled_close_candidate


def needs_fault_sign_answer(record: DiscrepancyRecord) -> bool:
    """Only an open CONFIRMED row of a kind that can never be booked
    (``NO_MATCHING_ALLOCATION`` or ``AMBIGUOUS_PARTIAL_REDUCE``) is routed by whether it
    carries a sign of a fault; asking about any other row would be a query nobody
    reads."""

    return (
        record.status is DiscrepancyStatus.CONFIRMED
        and record.resolved_at is None
        and record.kind in NEVER_BOOKABLE_KINDS
    )


async def fault_sign_ids(
    port: FaultSignsPort, records: Sequence[DiscrepancyRecord]
) -> frozenset[UUID]:
    """The ids, among ``records``, that carry a sign of a system fault: ONE question
    for the whole set, about the rows that need the answer, and none at all when
    there are none. A failed read raises."""

    asked = [record for record in records if needs_fault_sign_answer(record)]
    if not asked:
        return frozenset()
    return await port.fault_signs(asked)


async def user_only_ids(
    port: FaultSignsPort, records: Sequence[DiscrepancyRecord]
) -> frozenset[UUID]:
    """The ids, among ``records``, that are USER_ONLY: open, CONFIRMED
    ``NO_MATCHING_ALLOCATION`` or ``AMBIGUOUS_PARTIAL_REDUCE`` rows with no sign of a
    system fault. For the reads that need no more than that (the raw admin list, the
    user's own notices); the sorting reads go through ``sort_confirmed``."""

    signs = await fault_sign_ids(port, records)
    return frozenset(
        record.id
        for record in records
        if is_user_only(to_confirmed_row(record, (), record.id in signs))
    )


def to_confirmed_row(
    record: DiscrepancyRecord, approved_observations: Sequence[Observation], fault_sign: bool
) -> ConfirmedRow:
    return ConfirmedRow(
        status=record.status,
        resolved=record.resolved_at is not None,
        observation=Observation(record.kind, record.venue_net_base, record.ledger_net_base),
        open_allocation_count=len(record.open_allocation_ids),
        confirmed_at=record.confirmed_at,
        approved_observations=approved_observations,
        fault_sign=fault_sign,
        reconciled_close_pending=is_reconciled_close_candidate(record.kind, record.venue),
    )
