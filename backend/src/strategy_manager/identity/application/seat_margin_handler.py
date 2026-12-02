"""``SeatMarginHandler``: the ``access.seat_margin`` job (paid-plans PP.1, S1).

Cloudflare Access blocks a sign-in on a full seat count before it reaches the
app, so the margin is kept ahead of time, never at the attempt: every run reads
the seats held and frees the ones ``seats_to_free`` picks, in one call.

Self-scheduling like ``JobsPurgeHandler``: the successor is enqueued only after
the read and the free both returned, so a failure raises, retries, and never
forks the chain. Its last retry logs an error, which the alert bridge forwards.

Each run that read the seats also records what it read (``SeatSurveyPort``, paid-plans
D8), after its frees; a failed read records nothing, so the previous survey stays.

Without a Cloudflare account and token the job frees nothing and logs a warning
on every run, rather than dying: a chain that is not running looks the same as
a margin that is being kept.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol

from strategy_manager.identity.application.seat_survey import SeatSurveyPort, normalized
from strategy_manager.identity.domain.access_seats import (
    HeldSeat,
    SeatLostReason,
    seats_to_free,
)
from strategy_manager.shared.application.job import ClaimedJob, Job, JobKind
from strategy_manager.shared.application.ports import ClockPort, JobQueuePort

logger = logging.getLogger(__name__)


class AccessSeatsPort(Protocol):
    """The Access seats of the organization: who holds one, and freeing some."""

    async def held_seats(self) -> list[HeldSeat]: ...

    async def free(self, seat_uids: Sequence[str]) -> None: ...


class SeatMarginHandler:
    def __init__(
        self,
        seats: AccessSeatsPort | None,
        survey: SeatSurveyPort,
        queue: JobQueuePort,
        clock: ClockPort,
        interval_seconds: float,
        limit: int,
        margin: int,
        freed_last: frozenset[str],
    ) -> None:
        self._seats = seats
        self._survey = survey
        self._queue = queue
        self._clock = clock
        self._interval_seconds = interval_seconds
        self._limit = limit
        self._margin = margin
        self._freed_last = freed_last

    async def handle(self, job: ClaimedJob) -> None:
        del job  # the margin is organization-wide; the claimed job carries no payload
        if self._seats is None:
            logger.warning(
                "access seat margin: CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN is not set, "
                "so no seat is freed and a full count will block new sign-ins"
            )
        else:
            await self._keep_margin(self._seats)
        await self._queue.enqueue(
            Job(
                kind=JobKind.ACCESS_SEAT_MARGIN,
                run_after=self._clock.now() + timedelta(seconds=self._interval_seconds),
            )
        )

    async def _keep_margin(self, seats: AccessSeatsPort) -> None:
        now = self._clock.now()
        held = await seats.held_seats()
        ranks = await self._survey.plan_ranks(now)
        to_free = seats_to_free(
            held,
            limit=self._limit,
            margin=self._margin,
            freed_last=self._freed_last,
            ranks=ranks,
        )
        remaining = held
        if to_free:
            freed = [seat.seat_uid for seat in to_free]
            await seats.free(freed)
            remaining = await self._confirm_freed(seats, freed)
        await self._record(now, remaining, freed_emails={normalized(s.email) for s in to_free})
        logger.info(
            "access seat margin: %d of %d seats held, freed %d to keep %d free",
            len(held),
            self._limit,
            len(to_free),
            self._margin,
        )

    async def _record(
        self, now: datetime, remaining: Sequence[HeldSeat], freed_emails: set[str]
    ) -> None:
        """Keeps what the run read (D8): a seat held before and gone now was lost, by
        ``MARGIN`` if this run freed it and ``EXPIRED`` if it went on its own."""
        still_held = {normalized(seat.email) for seat in remaining}
        lost = {
            email: SeatLostReason.MARGIN if email in freed_emails else SeatLostReason.EXPIRED
            for email in await self._survey.previously_held()
            if email not in still_held
        }
        await self._survey.record(observed_at=now, held=remaining, lost=lost)

    async def _confirm_freed(
        self, seats: AccessSeatsPort, freed: list[str]
    ) -> list[HeldSeat]:
        """A free answered ``success: true`` proves nothing by itself, so the seats
        are read again. One still held is an error, which the alert bridge
        forwards; the chain goes on, and the next run tries again. Returns what the
        second read found: the truth the survey records."""
        remaining = await seats.held_seats()
        still_held = {seat.seat_uid for seat in remaining} & set(freed)
        if still_held:
            logger.error(
                "access seat margin: Cloudflare accepted the free, but %d of the %d seats "
                "it was asked to free are still held",
                len(still_held),
                len(freed),
            )
        return remaining
