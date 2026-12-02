"""``SeatMarginHandler``: the self-scheduling ``access.seat_margin`` job (paid-plans PP.1, S1).

It reads the Access seats, frees the ones ``seats_to_free`` picks and enqueues its own
successor only after both calls succeed, so a failure retries instead of forking the chain.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from strategy_manager.identity.application.seat_margin_handler import SeatMarginHandler
from strategy_manager.identity.domain.access_seats import HeldSeat, SeatLostReason
from strategy_manager.shared.application.job import ClaimedJob, Job, JobKind

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
INTERVAL = 600.0


class FrozenClock:
    def now(self) -> datetime:
        return NOW


class SpyQueue:
    def __init__(self) -> None:
        self.enqueued: list[Job] = []

    async def enqueue(self, job: Job) -> object:
        self.enqueued.append(job)
        return uuid4()


class FakeSeats:
    def __init__(
        self,
        held: list[HeldSeat],
        *,
        read_fails: Exception | None = None,
        free_fails: Exception | None = None,
        free_is_ignored: bool = False,
    ) -> None:
        self._held = held
        self._read_fails = read_fails
        self._free_fails = free_fails
        self._free_is_ignored = free_is_ignored
        self.freed: list[list[str]] = []
        self.reads = 0

    async def held_seats(self) -> list[HeldSeat]:
        self.reads += 1
        if self._read_fails is not None:
            raise self._read_fails
        return list(self._held)

    async def free(self, seat_uids: Sequence[str]) -> None:
        if self._free_fails is not None:
            raise self._free_fails
        self.freed.append(list(seat_uids))
        if not self._free_is_ignored:
            self._held = [seat for seat in self._held if seat.seat_uid not in seat_uids]


class FakeSurvey:
    """The stored survey: who held a seat at the previous run, the plan ranks, and what
    the handler recorded."""

    def __init__(
        self, *, ranks: dict[str, int] | None = None, previously: frozenset[str] = frozenset()
    ) -> None:
        self._ranks = ranks or {}
        self._previously = previously
        self.recorded: list[tuple[datetime, list[HeldSeat], dict[str, SeatLostReason]]] = []

    async def plan_ranks(self, now: datetime) -> dict[str, int]:
        return dict(self._ranks)

    async def previously_held(self) -> frozenset[str]:
        return self._previously

    async def record(
        self,
        *,
        observed_at: datetime,
        held: Sequence[HeldSeat],
        lost: dict[str, SeatLostReason],
    ) -> None:
        self.recorded.append((observed_at, list(held), dict(lost)))


def _held(count: int) -> list[HeldSeat]:
    return [
        HeldSeat(
            seat_uid=f"seat-{n}",
            email=f"user{n}@example.com",
            last_sign_in=NOW - timedelta(days=n),
        )
        for n in range(count)
    ]


def _job() -> ClaimedJob:
    return ClaimedJob(
        id=uuid4(), kind=JobKind.ACCESS_SEAT_MARGIN, payload={}, attempts=1, max_attempts=5
    )


def _build(
    seats: FakeSeats | None,
    freed_last: frozenset[str] = frozenset(),
    survey: FakeSurvey | None = None,
) -> tuple[SeatMarginHandler, SpyQueue]:
    queue = SpyQueue()
    handler = SeatMarginHandler(
        seats=seats,
        survey=survey or FakeSurvey(),
        queue=queue,
        clock=FrozenClock(),
        interval_seconds=INTERVAL,
        limit=50,
        margin=2,
        freed_last=freed_last,
    )
    return handler, queue


async def test_the_seats_the_rule_picks_are_freed_in_one_call() -> None:
    seats = FakeSeats(_held(50))
    handler, _ = _build(seats)

    await handler.handle(_job())

    assert seats.freed == [["seat-49", "seat-48"]]


async def test_nothing_is_sent_while_the_margin_is_free() -> None:
    seats = FakeSeats(_held(48))
    handler, _ = _build(seats)

    await handler.handle(_job())

    assert seats.freed == []


async def test_the_admin_passed_in_is_freed_last() -> None:
    held = _held(48)
    held.append(HeldSeat(seat_uid="admin", email="admin@example.com", last_sign_in=None))
    seats = FakeSeats(held)
    handler, _ = _build(seats, freed_last=frozenset({"admin@example.com"}))

    await handler.handle(_job())

    assert seats.freed == [["seat-47"]]


async def test_the_handler_re_enqueues_itself_one_interval_later() -> None:
    handler, queue = _build(FakeSeats(_held(50)))

    await handler.handle(_job())

    assert len(queue.enqueued) == 1
    successor = queue.enqueued[0]
    assert successor.kind == JobKind.ACCESS_SEAT_MARGIN
    assert successor.run_after == NOW + timedelta(seconds=INTERVAL)


@pytest.mark.parametrize("failure", ["read", "free"])
async def test_a_failed_call_raises_and_enqueues_no_successor(failure: str) -> None:
    boom = RuntimeError("cloudflare unavailable")
    seats = FakeSeats(
        _held(50),
        read_fails=boom if failure == "read" else None,
        free_fails=boom if failure == "free" else None,
    )
    handler, queue = _build(seats)

    with pytest.raises(RuntimeError):
        await handler.handle(_job())

    assert queue.enqueued == []


async def test_without_cloudflare_settings_nothing_is_freed_and_the_log_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler, queue = _build(None)

    with caplog.at_level(logging.WARNING):
        await handler.handle(_job())

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "CLOUDFLARE_API_TOKEN" in warnings[0].getMessage()
    assert len(queue.enqueued) == 1


async def test_a_free_cloudflare_accepts_but_does_not_apply_is_logged_as_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A PATCH answered ``success: true`` proves nothing by itself; the seats are read
    again, and a seat still held is an error the alert bridge forwards."""
    handler, queue = _build(FakeSeats(_held(50), free_is_ignored=True))

    with caplog.at_level(logging.INFO):
        await handler.handle(_job())

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "2 of the 2" in errors[0].getMessage()
    assert "@" not in errors[0].getMessage()
    assert "seat-" not in errors[0].getMessage()
    assert len(queue.enqueued) == 1


async def test_seats_freed_for_real_log_no_error(caplog: pytest.LogCaptureFixture) -> None:
    seats = FakeSeats(_held(50))
    handler, _ = _build(seats)

    with caplog.at_level(logging.INFO):
        await handler.handle(_job())

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert seats.reads == 2


async def test_with_nothing_to_free_the_seats_are_read_once() -> None:
    seats = FakeSeats(_held(48))
    handler, _ = _build(seats)

    await handler.handle(_job())

    assert seats.reads == 1


async def test_the_log_counts_the_seats_and_names_no_one(caplog: pytest.LogCaptureFixture) -> None:
    handler, _ = _build(FakeSeats(_held(50)))

    with caplog.at_level(logging.INFO):
        await handler.handle(_job())

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "50 of 50" in text
    assert "freed 2" in text
    assert "@" not in text
    assert "seat-" not in text


# --- the survey (paid-plans PP.2, D8) ----------------------------------------------


async def test_the_seats_held_after_the_run_are_recorded_with_the_runs_time() -> None:
    survey = FakeSurvey()
    handler, _ = _build(FakeSeats(_held(10)), survey=survey)

    await handler.handle(_job())

    [(observed_at, held, lost)] = survey.recorded
    assert observed_at == NOW
    assert [seat.seat_uid for seat in held] == [f"seat-{n}" for n in range(10)]
    assert lost == {}


async def test_what_the_job_freed_is_not_recorded_as_held_and_is_lost_by_margin() -> None:
    survey = FakeSurvey(previously=frozenset(f"user{n}@example.com" for n in range(50)))
    handler, _ = _build(FakeSeats(_held(50)), survey=survey)

    await handler.handle(_job())

    [(_, held, lost)] = survey.recorded
    assert len(held) == 48
    assert lost == {
        "user49@example.com": SeatLostReason.MARGIN,
        "user48@example.com": SeatLostReason.MARGIN,
    }


async def test_a_seat_gone_without_the_job_freeing_it_is_lost_as_expired() -> None:
    survey = FakeSurvey(previously=frozenset({"user0@example.com", "gone@example.com"}))
    handler, _ = _build(FakeSeats(_held(3)), survey=survey)

    await handler.handle(_job())

    [(_, _, lost)] = survey.recorded
    assert lost == {"gone@example.com": SeatLostReason.EXPIRED}


async def test_matching_the_survey_ignores_the_case_of_the_email() -> None:
    survey = FakeSurvey(previously=frozenset({"user0@example.com"}))
    seats = FakeSeats(
        [HeldSeat(seat_uid="s", email="User0@Example.com", last_sign_in=NOW)]
    )
    handler, _ = _build(seats, survey=survey)

    await handler.handle(_job())

    [(_, _, lost)] = survey.recorded
    assert lost == {}


async def test_a_free_the_cloudflare_ignored_is_recorded_as_still_held() -> None:
    survey = FakeSurvey(previously=frozenset(f"user{n}@example.com" for n in range(50)))
    handler, _ = _build(FakeSeats(_held(50), free_is_ignored=True), survey=survey)

    await handler.handle(_job())

    [(_, held, lost)] = survey.recorded
    assert len(held) == 50
    assert lost == {}


async def test_a_failed_read_records_nothing_and_still_raises() -> None:
    survey = FakeSurvey(previously=frozenset({"user0@example.com"}))
    seats = FakeSeats(_held(3), read_fails=RuntimeError("cloudflare unavailable"))
    handler, queue = _build(seats, survey=survey)

    with pytest.raises(RuntimeError):
        await handler.handle(_job())

    assert survey.recorded == []
    assert queue.enqueued == []


async def test_without_cloudflare_settings_nothing_is_recorded() -> None:
    survey = FakeSurvey()
    handler, _ = _build(None, survey=survey)

    await handler.handle(_job())

    assert survey.recorded == []


async def test_a_free_users_seat_is_freed_before_a_paying_users_with_an_older_sign_in() -> None:
    held = _held(49)
    held.append(
        HeldSeat(seat_uid="pro", email="pro@example.com", last_sign_in=NOW - timedelta(days=900))
    )
    seats = FakeSeats(held)
    survey = FakeSurvey(ranks={"pro@example.com": 1})
    handler, _ = _build(seats, survey=survey)

    await handler.handle(_job())

    assert seats.freed == [["seat-48", "seat-47"]]


async def test_the_admin_is_freed_after_a_paying_user() -> None:
    held = _held(48)
    held.append(HeldSeat(seat_uid="admin", email="admin@example.com", last_sign_in=None))
    held.append(HeldSeat(seat_uid="pro", email="pro@example.com", last_sign_in=None))
    seats = FakeSeats(held)
    survey = FakeSurvey(ranks={"pro@example.com": 1})
    handler, _ = _build(seats, freed_last=frozenset({"admin@example.com"}), survey=survey)

    await handler.handle(_job())

    assert seats.freed == [["seat-47", "seat-46"]]
