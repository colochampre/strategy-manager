"""``ReconciledClose``, what needs no database (manual-trading MT.5a, S6): which discrepancies
it will not even take the pool lock for. Only fakes: any port a refused row reaches raises.

The booking itself, the lock and the re-reads are proven on real PostgreSQL in
``test_reconciled_close_integration.py``.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from strategy_manager.reconciliation.application.ports import DiscrepancyRecord, PoolKey
from strategy_manager.reconciliation.application.reconciled_close import ReconciledClose
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyKind, DiscrepancyStatus
from tests.owner import OWNER_ID

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
GRACE = 3600
_FULL = DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE


def _row(
    *,
    kind: DiscrepancyKind = _FULL,
    venue: str = "usdt-m",
    confirmed_ago: int = GRACE,
    confirmed: bool = True,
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
        first_observed_at=NOW - timedelta(seconds=confirmed_ago + 60),
        last_observed_at=NOW,
        confirmed_at=NOW - timedelta(seconds=confirmed_ago) if confirmed else None,
        resolved_at=None,
        first_scan_id=uuid4(),
        last_scan_id=uuid4(),
        resolved_by_scan_id=None,
    )


class Untouchable:
    """A port the refused rows must never reach."""

    def __init__(self) -> None:
        self.touched: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def call(*args: object, **kwargs: object) -> None:
            self.touched.append(name)
            raise AssertionError(f"{name} must not be reached")

        return call


class FakeDiscrepancies:
    def __init__(self, rows: Sequence[DiscrepancyRecord]) -> None:
        self.rows = list(rows)

    async def list_discrepancies(
        self,
        pool: PoolKey | None = None,
        status: DiscrepancyStatus | None = None,
        open_only: bool = False,
    ) -> list[DiscrepancyRecord]:
        assert status is DiscrepancyStatus.CONFIRMED and open_only
        return list(self.rows)


class Clock:
    def now(self) -> datetime:
        return NOW


class Commit:
    def __init__(self) -> None:
        self.count = 0

    async def commit(self) -> None:
        self.count += 1


class NothingCovered:
    async def covered(self, rows: Sequence[DiscrepancyRecord]) -> frozenset[UUID]:
        return frozenset()


def _use_case(rows: Sequence[DiscrepancyRecord], *, dry_run: bool = False) -> tuple[
    ReconciledClose, Untouchable, Commit
]:
    untouchable, commit = Untouchable(), Commit()
    use_case = ReconciledClose(
        discrepancies=FakeDiscrepancies(rows),  # type: ignore[arg-type]
        coverage=NothingCovered(),
        resting_stops=untouchable,  # type: ignore[arg-type]
        locks=untouchable,  # type: ignore[arg-type]
        venue_positions=untouchable,  # type: ignore[arg-type]
        allocation_nets=untouchable,  # type: ignore[arg-type]
        allocation_owner=untouchable,  # type: ignore[arg-type]
        prices=untouchable,  # type: ignore[arg-type]
        usd_rates=untouchable,  # type: ignore[arg-type]
        writer=untouchable,  # type: ignore[arg-type]
        clock=Clock(),
        commit=commit,
        grace_seconds=GRACE,
        dry_run=dry_run,
    )
    return use_case, untouchable, commit


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(_row(venue="spot"), id="a spot pool behaves as it always did"),
        pytest.param(_row(venue="coin-m"), id="a pool that is not USDT-M"),
        pytest.param(
            _row(kind=DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION),
            id="a venue that is not flat",
        ),
        pytest.param(_row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE), id="ambiguous"),
        pytest.param(_row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION), id="no allocation"),
        pytest.param(_row(confirmed_ago=GRACE - 1), id="one second inside the grace"),
        pytest.param(_row(confirmed=False), id="no confirmation instant"),
    ],
)
async def test_a_row_that_is_not_a_futures_full_close_past_the_grace_is_never_touched(
    row: DiscrepancyRecord,
) -> None:
    use_case, untouchable, commit = _use_case([row])

    result = await use_case.run()

    assert (result.considered, result.closed, result.skipped) == (0, 0, 0)
    assert result.outcomes == {}
    assert untouchable.touched == []
    assert commit.count == 0


async def test_under_the_brake_nothing_is_read_and_it_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    use_case, untouchable, commit = _use_case([_row()], dry_run=True)

    with caplog.at_level(logging.DEBUG):
        result = await use_case.run()

    assert result.outcomes == {}
    assert untouchable.touched == []
    assert commit.count == 0
    assert any("DRY_RUN" in r.getMessage() for r in caplog.records)
