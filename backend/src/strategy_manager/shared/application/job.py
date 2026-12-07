"""Job queue DTOs shared across every module.

``Job`` is what a producer enqueues. ``ClaimedJob`` is what
``JobQueuePort.claim()`` hands to the worker, carrying the DB-assigned id and
attempt bookkeeping needed to decide retry vs. terminal failure.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID


class JobKind(StrEnum):
    """Every job kind processed by the worker, across all slices."""

    SIGNAL_PROCESS = "signal.process"
    # One signal reaching one subscription (multi-user AD5). Enqueued only by
    # ``FanOutSignal``; no handler is registered until C.6 wires it together
    # with ``signal.process -> FanOutSignal``.
    DELIVERY_PROCESS = "delivery.process"
    RESERVATION_SWEEP = "reservation.sweep"
    BALANCE_SYNC = "balance.sync"
    EXECUTION_SETTLE = "execution.settle"
    RECONCILIATION_SCAN = "reconciliation.scan"
    JOBS_PURGE = "jobs.purge"
    # The S5 continuation (design.md § S5): opens a signal's position only
    # after every close it awaits has settled FILLED. Not implemented by
    # this unit -- only the kind exists so ``enqueue_unique`` and the tests
    # around it have a real ``JobKind`` to enqueue.
    SIGNAL_OPEN_AFTER_CLOSE = "signal.open_after_close"
    # The periodic health check (``shared.application.watchdog``). A recurring
    # chain like the others, and deliberately so: it needs no scheduler, no
    # second process and no second thing that can die unnoticed. What it cannot
    # do is notice its OWN death -- see that module's docstring.
    WATCHDOG_CHECK = "watchdog.check"
    # Sweeps still-open CONFIRMED attributable discrepancies, fetches each
    # market's venue fill window, and freezes a ``booking_proposals`` row
    # (design.md § 1, "Book venue-originated closes"). Self-scheduling like
    # ``RECONCILIATION_SCAN``, with its OWN ``_SkipAnnouncement`` --
    # ``reconciliation.application.booking_prepare_handler``'s own docstring
    # explains why it never shares the scan handler's singleton.
    RECONCILIATION_PREPARE_BOOKING = "reconciliation.prepare_booking"
    # Finds the stop that rests for a live opening once its fills are recorded, and
    # closes the position at once when none does (subscriber-safety SS.5). Enqueued
    # by ``SettleExecution`` in the transaction that records the fills.
    PROTECTIVE_STOP_CONFIRM = "protective_stop.confirm"
    # Reads every resting protective stop at the venue and books the fills of one that
    # fired (subscriber-safety SS.7). A recurring chain like the reconciliation scan, seeded
    # and watched through ``RECURRING_KINDS``.
    PROTECTIVE_STOP_WATCH = "protective_stop.watch"
    # A user's own position, closed at market because they asked for it from the panel
    # (subscriber-safety SS.9). Enqueued by the API, which never opens a key, with
    # ``{"user_id", "allocation_id"}``; the worker closes it with that user's key.
    MANUAL_CLOSE = "execution.manual_close"
    # Keeps a margin of free Cloudflare Access seats by freeing the oldest sign-ins
    # (paid-plans PP.1). A recurring chain, seeded and watched through ``RECURRING_KINDS``.
    ACCESS_SEAT_MARGIN = "access.seat_margin"
    # Reads each network's confirmed USDT transfers to the users' deposit addresses and
    # credits them (paid-plans PP.5c). A recurring chain, seeded and watched through
    # ``RECURRING_KINDS``.
    DEPOSIT_SCAN = "deposit.scan"
    # Renews the plans of the users whose renewal is on, from their balance, on the plan's
    # date (paid-plans PP.5d). A recurring chain, seeded and watched through
    # ``RECURRING_KINDS``.
    PLAN_RENEWAL = "plan.renewal"


@dataclass(frozen=True, slots=True)
class Job:
    """A unit of work to enqueue. ``run_after=None`` means "as soon as possible"."""

    kind: JobKind
    payload: dict[str, Any] = field(default_factory=dict)
    run_after: datetime | None = None
    max_attempts: int = 5
    dedupe_key: str | None = None


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    """A job claimed by a worker, with its current attempt count."""

    id: UUID
    kind: JobKind
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
