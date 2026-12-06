"""``DepositScanHandler``: the self-scheduling ``deposit.scan`` job (paid-plans PP.5c, D22).

Like the seat margin job it enqueues its own successor after the run, so the chain never
forks. Unlike it, a network that fails is not the job failing: the scan logs it and the next
run reads it again, so the chain goes on whatever one network did.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from strategy_manager.billing.application.deposit_scan_handler import DepositScanHandler
from strategy_manager.billing.application.scan_deposits import NetworkScan, ScanReport
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.shared.application.job import ClaimedJob, Job, JobKind

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
INTERVAL = 300.0


class _Clock:
    def now(self) -> datetime:
        return NOW


class _Queue:
    def __init__(self) -> None:
        self.enqueued: list[Job] = []

    async def enqueue(self, job: Job) -> object:
        self.enqueued.append(job)
        return uuid4()


class _Scan:
    def __init__(self, report: ScanReport | None = None, fails: Exception | None = None) -> None:
        self.runs = 0
        self._report = report or ScanReport()
        self._fails = fails

    async def execute(self) -> ScanReport:
        self.runs += 1
        if self._fails is not None:
            raise self._fails
        return self._report


def _job() -> ClaimedJob:
    return ClaimedJob(id=uuid4(), kind=JobKind.DEPOSIT_SCAN, payload={}, attempts=1, max_attempts=5)


def _handler(scan: Any, queue: _Queue) -> DepositScanHandler:
    return DepositScanHandler(scan, queue, _Clock(), INTERVAL)


async def test_a_run_scans_once_and_enqueues_its_successor_after_the_interval() -> None:
    scan, queue = _Scan(), _Queue()

    await _handler(scan, queue).handle(_job())

    assert scan.runs == 1
    [successor] = queue.enqueued
    assert successor.kind is JobKind.DEPOSIT_SCAN
    assert successor.run_after == NOW + timedelta(seconds=INTERVAL)


async def test_a_network_that_failed_does_not_stop_the_chain() -> None:
    report = ScanReport([NetworkScan(Network.BSC, failed=True), NetworkScan(Network.TRON)])
    scan, queue = _Scan(report), _Queue()

    await _handler(scan, queue).handle(_job())

    assert len(queue.enqueued) == 1


async def test_a_scan_that_itself_raises_retries_the_job_and_forks_nothing() -> None:
    scan, queue = _Scan(fails=RuntimeError("the rollback failed")), _Queue()

    with pytest.raises(RuntimeError):
        await _handler(scan, queue).handle(_job())

    assert queue.enqueued == []
