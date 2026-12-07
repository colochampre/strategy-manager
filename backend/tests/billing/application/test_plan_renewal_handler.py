"""``PlanRenewalHandler``: the self-scheduling ``plan.renewal`` job (paid-plans PP.5d, D24).

Like the deposit scan it enqueues its own successor after the run, so the chain never forks.
A user whose renewal failed is not the job failing: ``RenewPlans`` logs and goes on, so the
chain does too.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from strategy_manager.billing.application.plan_renewal_handler import PlanRenewalHandler
from strategy_manager.billing.application.renew_plans import RenewalReport
from strategy_manager.shared.application.job import ClaimedJob, Job, JobKind

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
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


class _Run:
    def __init__(self, report: RenewalReport | None = None, fails: Exception | None = None) -> None:
        self.runs = 0
        self._report = report or RenewalReport()
        self._fails = fails

    async def execute(self) -> RenewalReport:
        self.runs += 1
        if self._fails is not None:
            raise self._fails
        return self._report


def _job() -> ClaimedJob:
    return ClaimedJob(id=uuid4(), kind=JobKind.PLAN_RENEWAL, payload={}, attempts=1, max_attempts=5)


def _handler(run: Any, queue: _Queue) -> PlanRenewalHandler:
    return PlanRenewalHandler(run, queue, _Clock(), INTERVAL)


async def test_a_run_renews_once_and_enqueues_its_successor_after_the_interval() -> None:
    run, queue = _Run(), _Queue()

    await _handler(run, queue).handle(_job())

    assert run.runs == 1
    [successor] = queue.enqueued
    assert successor.kind is JobKind.PLAN_RENEWAL
    assert successor.run_after == NOW + timedelta(seconds=INTERVAL)


async def test_it_logs_one_info_line_with_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    run = _Run(RenewalReport(renewed=3, not_done=2, skipped=1, failed=4))

    with caplog.at_level(logging.INFO):
        await _handler(run, _Queue()).handle(_job())

    [record] = [r for r in caplog.records if r.levelno == logging.INFO]
    assert record.getMessage() == (
        "plan renewal: 3 renewed, 2 not done (balance short), 1 skipped, 4 failed"
    )


async def test_a_run_with_nobody_due_still_logs_its_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        await _handler(_Run(), _Queue()).handle(_job())

    [record] = [r for r in caplog.records if r.levelno == logging.INFO]
    assert record.getMessage() == (
        "plan renewal: 0 renewed, 0 not done (balance short), 0 skipped, 0 failed"
    )


async def test_users_that_failed_do_not_stop_the_chain() -> None:
    run, queue = _Run(RenewalReport(failed=2)), _Queue()

    await _handler(run, queue).handle(_job())

    assert len(queue.enqueued) == 1


async def test_a_run_that_itself_raises_retries_the_job_and_forks_nothing() -> None:
    run, queue = _Run(fails=RuntimeError("the candidates could not be read")), _Queue()

    with pytest.raises(RuntimeError):
        await _handler(run, queue).handle(_job())

    assert queue.enqueued == []
