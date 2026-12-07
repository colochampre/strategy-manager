"""``PlanRenewalHandler``: the ``plan.renewal`` job (paid-plans PP.5d, D24).

Self-scheduling like ``DepositScanHandler``: the successor is enqueued after the run, so a
run that raises retries the job and never forks the chain. A user whose renewal fails is not
the run raising: ``RenewPlans`` logs it by exception type and the next run tries that user
again, so the chain goes on and every other user was renewed all the same.
"""

import logging
from datetime import timedelta

from strategy_manager.billing.application.renew_plans import RenewPlans
from strategy_manager.shared.application.job import ClaimedJob, Job, JobKind
from strategy_manager.shared.application.ports import ClockPort, JobQueuePort

logger = logging.getLogger(__name__)


class PlanRenewalHandler:
    def __init__(
        self,
        renewal: RenewPlans,
        queue: JobQueuePort,
        clock: ClockPort,
        interval_seconds: float,
    ) -> None:
        self._renewal = renewal
        self._queue = queue
        self._clock = clock
        self._interval_seconds = interval_seconds

    async def handle(self, job: ClaimedJob) -> None:
        del job  # the run is system-wide; the claimed job carries no payload
        report = await self._renewal.execute()
        logger.info(
            "plan renewal: %d renewed, %d not done (balance short), %d skipped, %d failed",
            report.renewed,
            report.not_done,
            report.skipped,
            report.failed,
        )
        await self._queue.enqueue(
            Job(
                kind=JobKind.PLAN_RENEWAL,
                run_after=self._clock.now() + timedelta(seconds=self._interval_seconds),
            )
        )
