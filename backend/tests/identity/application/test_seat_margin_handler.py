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
from strategy_manager.identity.domain.access_seats import HeldSeat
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
    seats: FakeSeats | None, freed_last: frozenset[str] = frozenset()
) -> tuple[SeatMarginHandler, SpyQueue]:
    queue = SpyQueue()
    handler = SeatMarginHandler(
        seats=seats,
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
