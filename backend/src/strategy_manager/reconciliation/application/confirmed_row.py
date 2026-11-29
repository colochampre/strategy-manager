"""One way to build the ``ConfirmedRow`` the ``needs_owner`` rule reads, shared
by ``AnnounceNeedsOwner`` (the worker's alert) and ``ReadConfirmed`` (the
panel's route), so the alert and the view can never sort the same row two
ways (design.md PR 15 addendum § D).

``touched`` is the one input the row itself does not carry (manual-trading
MT.2): whether the system ever acted on the row's user's market. It is asked
of ``TouchedMarketsPort`` once per read, for the rows that need it only.
"""

from collections.abc import Sequence
from uuid import UUID

from strategy_manager.reconciliation.application.ports import (
    DiscrepancyRecord,
    TouchedMarketsPort,
)
from strategy_manager.reconciliation.domain.attention import ConfirmedRow, is_user_only
from strategy_manager.reconciliation.domain.discrepancy import (
    DiscrepancyKind,
    DiscrepancyStatus,
    Observation,
)
from strategy_manager.reconciliation.domain.reconciled_close import is_reconciled_close_candidate


def needs_touched_answer(record: DiscrepancyRecord) -> bool:
    """Only an open CONFIRMED ``NO_MATCHING_ALLOCATION`` is routed by whether
    the system touched its market; asking about any other row would be a query
    nobody reads."""

    return (
        record.status is DiscrepancyStatus.CONFIRMED
        and record.resolved_at is None
        and record.kind is DiscrepancyKind.NO_MATCHING_ALLOCATION
    )


async def touched_ids(
    port: TouchedMarketsPort, records: Sequence[DiscrepancyRecord]
) -> frozenset[UUID]:
    """The ids, among ``records``, whose market the system touched: ONE question
    for the whole set, about the rows that need the answer, and none at all when
    there are none. A failed read raises."""

    asked = [record for record in records if needs_touched_answer(record)]
    if not asked:
        return frozenset()
    return await port.touched(asked)


async def user_only_ids(
    port: TouchedMarketsPort, records: Sequence[DiscrepancyRecord]
) -> frozenset[UUID]:
    """The ids, among ``records``, that are USER_ONLY: open, CONFIRMED
    ``NO_MATCHING_ALLOCATION`` rows on a market the system never touched for
    their user. For the reads that need no more than that (the raw admin list,
    the user's own notice); the sorting reads go through ``sort_confirmed``."""

    touched = await touched_ids(port, records)
    return frozenset(
        record.id
        for record in records
        if is_user_only(to_confirmed_row(record, (), record.id in touched))
    )


def to_confirmed_row(
    record: DiscrepancyRecord, approved_observations: Sequence[Observation], touched: bool
) -> ConfirmedRow:
    return ConfirmedRow(
        status=record.status,
        resolved=record.resolved_at is not None,
        observation=Observation(record.kind, record.venue_net_base, record.ledger_net_base),
        open_allocation_count=len(record.open_allocation_ids),
        confirmed_at=record.confirmed_at,
        approved_observations=approved_observations,
        touched=touched,
        reconciled_close_pending=is_reconciled_close_candidate(record.kind, record.venue),
    )
