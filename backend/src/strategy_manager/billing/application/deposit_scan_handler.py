"""``DepositScanHandler``: the ``deposit.scan`` job (paid-plans PP.5c, S7, S8, D22).

Self-scheduling like ``SeatMarginHandler``: the successor is enqueued after the scan, so a
scan that raises retries the job and never forks the chain. A network that fails is not the
scan raising: ``ScanDeposits`` logs it by name and the next run reads it again, so the chain
goes on and the other network was read all the same.
"""

import logging
from datetime import timedelta

from strategy_manager.billing.application.scan_deposits import ScanDeposits
from strategy_manager.shared.application.job import ClaimedJob, Job, JobKind
from strategy_manager.shared.application.ports import ClockPort, JobQueuePort

logger = logging.getLogger(__name__)


class DepositScanHandler:
    def __init__(
        self,
        scan: ScanDeposits,
        queue: JobQueuePort,
        clock: ClockPort,
        interval_seconds: float,
    ) -> None:
        self._scan = scan
        self._queue = queue
        self._clock = clock
        self._interval_seconds = interval_seconds

    async def handle(self, job: ClaimedJob) -> None:
        del job  # the scan is system-wide; the claimed job carries no payload
        report = await self._scan.execute()
        logger.info(
            "deposit scan: %s",
            "; ".join(
                f"{n.network.value} credited {n.credited}, already credited "
                f"{n.already_credited}, ignored {n.ignored}{', FAILED' if n.failed else ''}"
                for n in report.networks
            )
            or "no network is read",
        )
        await self._queue.enqueue(
            Job(
                kind=JobKind.DEPOSIT_SCAN,
                run_after=self._clock.now() + timedelta(seconds=self._interval_seconds),
            )
        )
