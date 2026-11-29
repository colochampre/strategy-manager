"""Manual-trading MT.5a (S6): the two readers of "who must act" (the panel's confirmed read and
the worker's announcement) keep a flat FUTURES venue off the admin until the system's own
reconciled close has had its grace plus 15 minutes, and route every other row as before.

Only fakes: the ports are in memory.
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from strategy_manager.reconciliation.application.announce_needs_owner import (
    AnnounceNeedsOwner,
    reset_announcements,
)
from strategy_manager.reconciliation.application.ports import (
    AllocationStrategy,
    ApprovedProposalSummary,
    DiscrepancyRecord,
    PoolKey,
)
from strategy_manager.reconciliation.application.read_confirmed import ReadConfirmed
from strategy_manager.reconciliation.domain.attention import NeedsOwnerReason
from strategy_manager.reconciliation.domain.discrepancy import (
    DiscrepancyKind,
    DiscrepancyStatus,
    Observation,
)
from tests.owner import OWNER_ID
from tests.reconciliation.application.fake_fault_signs import FakeFaultSigns

T0 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
GRACE = 300
RECONCILED_GRACE = 3600
MARGIN = 15 * 60


class FixedClock:
    def now(self) -> datetime:
        return T0


def _row(
    kind: DiscrepancyKind = DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
    confirmed_ago: int = GRACE + 60,
    venue: str = "usdt-m",
) -> DiscrepancyRecord:
    return DiscrepancyRecord(
        id=uuid4(),
        user_id=OWNER_ID,
        exchange="bybit",
        venue=venue,
        settlement_currency="USDT",
        symbol="STXUSDT",
        kind=kind,
        venue_net_base=Decimal("0"),
        ledger_net_base=Decimal("0.5"),
        open_allocation_ids=(uuid4(),),
        consecutive_scans=2,
        status=DiscrepancyStatus.CONFIRMED,
        first_observed_at=T0 - timedelta(seconds=confirmed_ago + 30),
        last_observed_at=T0,
        confirmed_at=T0 - timedelta(seconds=confirmed_ago),
        resolved_at=None,
        first_scan_id=uuid4(),
        last_scan_id=uuid4(),
        resolved_by_scan_id=None,
    )


class FakeDiscrepancies:
    def __init__(self, rows: Sequence[DiscrepancyRecord]) -> None:
        self.rows = list(rows)

    async def list_discrepancies(
        self,
        pool: PoolKey | None = None,
        status: DiscrepancyStatus | None = None,
        open_only: bool = False,
    ) -> list[DiscrepancyRecord]:
        return list(self.rows)


class NoProposals:
    async def approved_since(self, since: datetime) -> Sequence[ApprovedProposalSummary]:
        return []

    async def approved_observations(
        self, discrepancy_ids: Sequence[UUID]
    ) -> Mapping[UUID, Sequence[Observation]]:
        return {}


class NoNames:
    async def strategies_for(
        self, allocation_ids: Sequence[UUID]
    ) -> dict[UUID, AllocationStrategy]:
        return {}


def _reader(
    rows: Sequence[DiscrepancyRecord], reconciled_grace: int | None = RECONCILED_GRACE
) -> ReadConfirmed:
    return ReadConfirmed(
        discrepancies=FakeDiscrepancies(rows),  # type: ignore[arg-type]
        proposals=NoProposals(),
        names=NoNames(),
        clock=FixedClock(),
        grace_seconds=GRACE,
        dry_run=False,
        fault_signs=FakeFaultSigns(),
        reconciled_close_grace_seconds=reconciled_grace,
    )


async def _announced(
    rows: Sequence[DiscrepancyRecord],
    caplog: pytest.LogCaptureFixture,
    reconciled_grace: int | None = RECONCILED_GRACE,
) -> list[logging.LogRecord]:
    reset_announcements()
    announcer = AnnounceNeedsOwner(
        discrepancies=FakeDiscrepancies(rows),  # type: ignore[arg-type]
        approved=NoProposals(),
        clock=FixedClock(),
        grace_seconds=GRACE,
        reminder_seconds=86400,
        fault_signs=FakeFaultSigns(),
        reconciled_close_grace_seconds=reconciled_grace,
    )
    with caplog.at_level(logging.DEBUG):
        await announcer.run({})
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_the_panel_read_keeps_a_flat_futures_venue_off_the_admin_until_the_margin() -> None:
    inside = _row(confirmed_ago=RECONCILED_GRACE + MARGIN - 1)
    past = _row(confirmed_ago=RECONCILED_GRACE + MARGIN + 1)

    reading = await _reader([inside, past]).read()

    assert [d.discrepancy_id for d in reading.being_booked] == [inside.id]
    [needing] = reading.needs_owner
    assert needing.discrepancy_id == past.id
    assert needing.reason is NeedsOwnerReason.NOT_BOOKED


async def test_the_panel_read_routes_every_other_row_as_before() -> None:
    spot = _row(venue="spot", confirmed_ago=GRACE + 60)
    single = _row(kind=DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION, confirmed_ago=GRACE + 60)
    ambiguous = _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE, confirmed_ago=10)

    reading = await _reader([spot, single, ambiguous]).read()

    assert {d.discrepancy_id for d in reading.needs_owner} == {spot.id, single.id, ambiguous.id}
    assert reading.being_booked == ()


async def test_the_panel_read_without_the_setting_is_the_old_routing() -> None:
    row = _row(confirmed_ago=GRACE + 60)

    reading = await _reader([row], reconciled_grace=None).read()

    assert [d.discrepancy_id for d in reading.needs_owner] == [row.id]


async def test_the_announcement_does_not_tell_the_admin_of_a_flat_futures_venue_still_pending(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert await _announced([_row(confirmed_ago=GRACE + 600)], caplog) == []


async def test_the_announcement_tells_the_admin_once_the_system_path_has_failed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = _row(confirmed_ago=RECONCILED_GRACE + MARGIN + 1)

    errors = await _announced([row], caplog)

    assert len(errors) == 1
    assert str(row.id) in errors[0].getMessage()


async def test_the_announcement_still_tells_the_admin_of_every_other_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    spot = _row(venue="spot", confirmed_ago=GRACE + 60)

    errors = await _announced([spot], caplog)

    assert len(errors) == 1
    assert str(spot.id) in errors[0].getMessage()
