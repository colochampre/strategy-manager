"""``RenewPlans``: the run of the plan renewal over every user it is due for (paid-plans PP.5d,
D24).

The candidates are listed without a lock, and each is renewed in a transaction of its own,
so one user's failure rolls back that user alone and the others go on.
"""

import logging
from dataclasses import dataclass

from strategy_manager.billing.application.ports import PlanRenewals
from strategy_manager.billing.domain.account import RenewalOutcome
from strategy_manager.shared.application.ports import ClockPort

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RenewalReport:
    """Counts only: nothing here names a user."""

    renewed: int = 0
    not_done: int = 0
    skipped: int = 0
    failed: int = 0


class RenewPlans:
    def __init__(self, renewals: PlanRenewals, clock: ClockPort) -> None:
        self._renewals = renewals
        self._clock = clock

    async def execute(self) -> RenewalReport:
        now = self._clock.now()
        counts = dict.fromkeys(RenewalOutcome, 0)
        failed = 0
        for user_id in await self._renewals.candidates(now):
            try:
                counts[await self._renewals.renew(user_id, now)] += 1
            except Exception as exc:
                # Rolled back by the renewal's own transaction. The type only: a message may
                # carry an id or an address, and the next run tries this user again.
                failed += 1
                logger.error("plan renewal: one user's renewal failed (%s)", type(exc).__name__)
        return RenewalReport(
            renewed=counts[RenewalOutcome.RENEWED],
            not_done=counts[RenewalOutcome.NOT_DONE],
            skipped=counts[RenewalOutcome.SKIPPED],
            failed=failed,
        )
