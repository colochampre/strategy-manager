"""``AnnounceNeedsOwner`` -- one ERROR record for the confirmed discrepancies
that need the owner, and a daily reminder under its own template (spec
"Confirmed Discrepancies Needing The Owner Are Announced" and "A Daily Reminder
Repeats What Still Needs The Owner"; design.md PR 15 addendum § E; owner
decision 66 Q3 and Q4, 2026-10-16; requirement R19: no quantity, price or fee
in an alert).
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from strategy_manager.reconciliation.application import announce_needs_owner as module
from strategy_manager.reconciliation.application.announce_needs_owner import (
    AnnounceNeedsOwner,
    reset_announcements,
)
from strategy_manager.reconciliation.application.ports import (
    DiscrepancyRecord,
    PoolKey,
)
from strategy_manager.reconciliation.domain.booking import BOOKING_REFUSAL_PHRASES, BookingRefusal
from strategy_manager.reconciliation.domain.discrepancy import (
    DiscrepancyKind,
    DiscrepancyStatus,
    Observation,
)
from tests.owner import OWNER_ID
from tests.reconciliation.application.fake_fault_signs import FakeFaultSigns

T0 =datetime(2026, 10, 16, 12, 0, 0, tzinfo=UTC)
GRACE = 300
REMINDER = 86400

ANNOUNCEMENT_TEMPLATE = "confirmed discrepancies need the owner: %s"
REMINDER_TEMPLATE = "reminder: %d confirmed discrepancies still need the owner: %s"
ROUTED_TO_USERS_TEMPLATE = (
    "%d confirmed discrepancies with no sign of a system fault were left to their "
    "own users, not announced: %s"
)

# Quantities that must never reach a record (R19): distinctive on purpose.
VENUE_NET = Decimal("123.456")
LEDGER_NET = Decimal("654.321")


class MutableClock:
    def __init__(self, now: datetime = T0) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


def _row(
    kind: DiscrepancyKind = DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
    confirmed_ago: int = GRACE + 60,
    allocations: int = 1,
    symbol: str = "STXUSDT",
    status: DiscrepancyStatus = DiscrepancyStatus.CONFIRMED,
) -> DiscrepancyRecord:
    return DiscrepancyRecord(
        id=uuid4(),
        user_id=OWNER_ID,
        exchange="bybit",
        venue="usdt-m",
        settlement_currency="USDT",
        symbol=symbol,
        kind=kind,
        venue_net_base=VENUE_NET,
        ledger_net_base=LEDGER_NET,
        open_allocation_ids=tuple(uuid4() for _ in range(allocations)),
        consecutive_scans=2,
        status=status,
        first_observed_at=T0 - timedelta(seconds=confirmed_ago + 30),
        last_observed_at=T0,
        confirmed_at=T0 - timedelta(seconds=confirmed_ago),
        resolved_at=None,
        first_scan_id=uuid4(),
        last_scan_id=uuid4(),
        resolved_by_scan_id=None,
    )


class FakeDiscrepancies:
    def __init__(self, rows: Sequence[DiscrepancyRecord] = ()) -> None:
        self.rows = list(rows)

    async def list_discrepancies(
        self,
        pool: PoolKey | None = None,
        status: DiscrepancyStatus | None = None,
        open_only: bool = False,
    ) -> list[DiscrepancyRecord]:
        assert status is DiscrepancyStatus.CONFIRMED and open_only
        return list(self.rows)


class FakeApproved:
    def __init__(self) -> None:
        self.by_discrepancy: dict[UUID, list[Observation]] = {}

    async def approved_observations(
        self, discrepancy_ids: Sequence[UUID]
    ) -> Mapping[UUID, Sequence[Observation]]:
        return {i: self.by_discrepancy[i] for i in discrepancy_ids if i in self.by_discrepancy}


class Harness:
    def __init__(
        self, rows: Sequence[DiscrepancyRecord] = (), fault_signs: FakeFaultSigns | None = None
    ) -> None:
        self.discrepancies = FakeDiscrepancies(rows)
        self.approved = FakeApproved()
        self.clock = MutableClock()
        self.reasons: dict[UUID, BookingRefusal] = {}
        self.fault_signs = fault_signs or FakeFaultSigns()
        self.use_case = AnnounceNeedsOwner(
            discrepancies=self.discrepancies,  # type: ignore[arg-type]
            approved=self.approved,
            clock=self.clock,
            grace_seconds=GRACE,
            reminder_seconds=REMINDER,
            fault_signs=self.fault_signs,
        )

    async def run(self) -> None:
        await self.use_case.run(self.reasons)


@pytest.fixture(autouse=True)
def _nothing_announced() -> None:
    """The memory of what was announced is process-wide; no test inherits it."""

    reset_announcements()


def _errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.ERROR]


# --- The announcement (cd.1.17) ---------------------------------------------


async def test_two_new_items_are_announced_in_one_error_with_reason_phrase_and_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unbooked = _row(kind=DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION, symbol="STXUSDT")
    ambiguous = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, symbol="SOLUSDT")
    harness = Harness([unbooked, ambiguous])
    harness.reasons[unbooked.id] = BookingRefusal.SUM_MISMATCH  # this run's sweep

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    errors = _errors(caplog)
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert str(unbooked.id) in message and str(ambiguous.id) in message
    assert "STXUSDT" in message and "SOLUSDT" in message
    assert "ATTRIBUTABLE_SINGLE_ALLOCATION" in message and "NO_MATCHING_ALLOCATION" in message
    assert "bybit" in message and "usdt-m" in message and "USDT" in message
    assert "SUM_MISMATCH" in message
    assert BOOKING_REFUSAL_PHRASES[BookingRefusal.SUM_MISMATCH] in message
    assert "NOT_BOOKABLE" in message


async def test_not_bookable_names_the_kind_inside_its_own_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Design § E: "``NOT_BOOKABLE`` with the kind"."""

    row = _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE)

    with caplog.at_level(logging.DEBUG):
        await Harness([row]).run()

    assert (
        "NOT_BOOKABLE (the venue difference is of a kind this system never books: "
        "AMBIGUOUS_PARTIAL_REDUCE)"
    ) in _errors(caplog)[0].getMessage()


async def test_a_close_shared_by_several_allocations_waits_for_its_booking_like_any_other(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Manual-trading MT.3: it is booked automatically, so inside the grace nobody is told."""

    row = _row(allocations=2, confirmed_ago=10)
    harness = Harness([row])

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    assert _errors(caplog) == []


@pytest.mark.parametrize(
    "refusal",
    [BookingRefusal.OPPOSITE_SIDES, BookingRefusal.BASE_FEE_SHARED, BookingRefusal.SPLIT_REFUSED],
)
async def test_a_shared_close_that_cannot_be_booked_names_its_refusal_once_the_grace_has_passed(
    caplog: pytest.LogCaptureFixture, refusal: BookingRefusal
) -> None:
    row = _row(allocations=2)  # confirmed past the grace
    harness = Harness([row])
    harness.reasons[row.id] = refusal  # what the sweep that refused it remembered

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    errors = _errors(caplog)
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert f"{refusal.value} ({BOOKING_REFUSAL_PHRASES[refusal]})" in message
    assert "SEVERAL_ALLOCATIONS" not in message
    assert str(row.id) in message
    # Never a quantity (R19).
    assert str(VENUE_NET) not in message and str(LEDGER_NET) not in message


async def test_a_reason_unknown_to_the_process_is_announced_as_reason_unknown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = _row()  # confirmed past the grace, nothing known about why
    harness = Harness([row])

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    errors = _errors(caplog)
    assert len(errors) == 1, "an unexplained item is never left out of the announcement"
    message = errors[0].getMessage()
    assert "REASON_UNKNOWN" in message
    assert "see the worker log" in message
    assert str(row.id) in message


async def test_nothing_is_announced_on_a_second_run(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([_row()])

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        caplog.clear()
        await harness.run()

    assert _errors(caplog) == []


async def test_an_item_is_announced_again_after_it_was_dropped_and_returns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = _row()
    harness = Harness([row])

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        assert len(_errors(caplog)) == 1
        caplog.clear()

        harness.discrepancies.rows = []  # it resolved itself
        await harness.run()
        assert _errors(caplog) == []

        harness.discrepancies.rows = [row]  # and it recurs
        await harness.run()

    assert len(_errors(caplog)) == 1


async def test_an_item_that_is_no_longer_needs_owner_is_dropped_from_the_announced_set(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Booked in between (an approved observation matches the row's current
    one), then unbooked again: the recurrence is announced anew."""

    row = _row()
    harness = Harness([row])
    with caplog.at_level(logging.DEBUG):
        await harness.run()
        caplog.clear()

        harness.approved.by_discrepancy[row.id] = [
            Observation(row.kind, row.venue_net_base, row.ledger_net_base)
        ]
        await harness.run()
        assert _errors(caplog) == []

        harness.approved.by_discrepancy.clear()
        await harness.run()

    assert len(_errors(caplog)) == 1


async def test_two_announcements_with_different_reasons_share_one_record_msg(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _row(), _row()
    harness = Harness([first])
    harness.reasons[first.id] = BookingRefusal.SUM_MISMATCH

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        harness.discrepancies.rows = [first, second]
        harness.reasons[second.id] = BookingRefusal.GROWS_OR_FLIPS
        await harness.run()

    errors = _errors(caplog)
    assert len(errors) == 2
    assert errors[0].msg == errors[1].msg == ANNOUNCEMENT_TEMPLATE
    assert errors[0].getMessage() != errors[1].getMessage()
    assert len(errors[0].args or ()) == 1, "the whole list is the template's one argument"


async def test_the_logger_is_not_under_the_alerts_namespace() -> None:
    assert not module.logger.name.startswith("strategy_manager.alerts")
    assert module.logger.name.startswith("strategy_manager.reconciliation")


async def test_the_record_holds_no_quantity_price_or_fee(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = _row()
    harness = Harness([row])

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    for record in caplog.records:
        text = record.getMessage()
        assert str(VENUE_NET) not in text and str(LEDGER_NET) not in text
        assert "123" not in text.replace(str(row.id), "")
        assert "654" not in text.replace(str(row.id), "")


async def test_an_automatic_booking_logs_nothing_above_info(
    caplog: pytest.LogCaptureFixture,
) -> None:
    being_booked = _row(confirmed_ago=10)
    booked = _row()
    harness = Harness([being_booked, booked])
    harness.approved.by_discrepancy[booked.id] = [
        Observation(booked.kind, booked.venue_net_base, booked.ledger_net_base)
    ]

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    assert [r for r in caplog.records if r.levelno > logging.INFO] == []


async def test_the_memory_of_reasons_forgets_a_discrepancy_that_is_no_longer_open() -> None:
    gone, kept = uuid4(), _row()
    harness = Harness([kept])
    harness.reasons[gone] = BookingRefusal.SUM_MISMATCH
    harness.reasons[kept.id] = BookingRefusal.GROWS_OR_FLIPS

    await harness.run()

    assert harness.reasons == {kept.id: BookingRefusal.GROWS_OR_FLIPS}


# --- The daily reminder (cd.1.19) --------------------------------------------


def _reminders(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in _errors(caplog) if str(r.msg).startswith("reminder:")]


async def test_the_reminder_fires_after_the_interval_under_its_own_template(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = _row()
    harness = Harness([row])
    harness.reasons[row.id] = BookingRefusal.SUM_MISMATCH

    with caplog.at_level(logging.DEBUG):
        await harness.run()  # the announcement
        caplog.clear()
        harness.clock.current = T0 + timedelta(seconds=REMINDER)
        await harness.run()

    errors = _errors(caplog)
    assert len(errors) == 1
    assert errors[0].msg == REMINDER_TEMPLATE
    assert errors[0].msg != ANNOUNCEMENT_TEMPLATE, "else the throttle folds it away"
    assert errors[0].args is not None and errors[0].args[0] == 1
    assert "SUM_MISMATCH" in errors[0].getMessage()
    assert str(row.id) in errors[0].getMessage()


async def test_the_reminder_lists_everything_that_still_needs_the_owner(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _row(), _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE)
    harness = Harness([first])

    with caplog.at_level(logging.DEBUG):
        await harness.run()  # announces first
        harness.discrepancies.rows = [first, second]
        harness.clock.current = T0 + timedelta(seconds=REMINDER // 2)
        await harness.run()  # announces second alone
        caplog.clear()
        harness.clock.current = T0 + timedelta(seconds=REMINDER + REMINDER // 2)
        await harness.run()

    reminders = _reminders(caplog)
    assert len(reminders) == 1
    assert reminders[0].args is not None and reminders[0].args[0] == 2
    assert str(first.id) in reminders[0].getMessage()
    assert str(second.id) in reminders[0].getMessage()


async def test_the_reminder_does_not_fire_early(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([_row()])

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        caplog.clear()
        harness.clock.current = T0 + timedelta(seconds=REMINDER - 1)
        await harness.run()

    assert _errors(caplog) == []


async def test_the_reminder_does_not_fire_when_nothing_needs_the_owner(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = _row()
    harness = Harness([row])

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        caplog.clear()
        harness.discrepancies.rows = []
        harness.clock.current = T0 + timedelta(seconds=REMINDER * 3)
        await harness.run()

    assert _errors(caplog) == []


async def test_the_reminder_is_timed_from_the_last_notice_not_from_the_start(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness([_row()])

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        harness.clock.current = T0 + timedelta(seconds=REMINDER)
        await harness.run()  # first reminder
        caplog.clear()
        harness.clock.current = T0 + timedelta(seconds=REMINDER * 2 - 1)
        await harness.run()  # one interval from the START, not from the reminder
        assert _errors(caplog) == []
        harness.clock.current = T0 + timedelta(seconds=REMINDER * 2)
        await harness.run()

    assert len(_reminders(caplog)) == 1


async def test_a_new_announcement_restarts_the_reminder_clock(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _row(), _row()
    harness = Harness([first])

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        harness.discrepancies.rows = [first, second]
        harness.clock.current = T0 + timedelta(seconds=REMINDER - 10)
        await harness.run()  # announces second, restarting the clock
        caplog.clear()
        harness.clock.current = T0 + timedelta(seconds=REMINDER + 10)
        await harness.run()

    assert _errors(caplog) == []


# --- MT.2, MT.5b: a trade with no sign of a system fault is its user's alone ----


def _infos(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.INFO and r.name == module.__name__]


async def test_an_orphan_with_no_sign_sends_no_error_and_leaves_one_info_line_with_its_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    orphan = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0)
    harness = Harness([orphan], fault_signs=FakeFaultSigns(signs=[]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    assert _errors(caplog) == []
    [info] = _infos(caplog)
    assert info.msg == ROUTED_TO_USERS_TEMPLATE
    assert str(orphan.id) in info.getMessage()
    assert info.args is not None and info.args[0] == 1
    assert "@" not in info.getMessage()


async def test_an_orphan_with_no_sign_is_never_reminded_either(
    caplog: pytest.LogCaptureFixture,
) -> None:
    orphan = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0)
    harness = Harness([orphan], fault_signs=FakeFaultSigns(signs=[]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        harness.clock.current = T0 + timedelta(seconds=REMINDER * 3)
        await harness.run()

    assert _errors(caplog) == []


async def test_the_info_line_is_left_in_every_run_that_routes_a_row_to_its_user(
    caplog: pytest.LogCaptureFixture,
) -> None:
    orphan = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0)
    harness = Harness([orphan], fault_signs=FakeFaultSigns(signs=[]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        await harness.run()
        assert [r.msg for r in _infos(caplog)] == [ROUTED_TO_USERS_TEMPLATE] * 2, "one line per run"
        caplog.clear()
        harness.discrepancies.rows = []
        await harness.run()

    assert _infos(caplog) == [], "no row routed to its user, no line"


async def test_an_orphan_that_gains_a_sign_is_announced_on_the_next_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    orphan = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0)
    fault_signs = FakeFaultSigns(signs=[])
    harness = Harness([orphan], fault_signs=fault_signs)

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        assert _errors(caplog) == []
        fault_signs.sign_ids = {orphan.id}
        await harness.run()

    [error] = _errors(caplog)
    assert str(orphan.id) in error.getMessage()
    assert "NOT_BOOKABLE" in error.getMessage()


async def test_an_orphan_with_a_sign_is_announced_as_before_and_leaves_no_info_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    orphan = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0)
    harness = Harness([orphan], fault_signs=FakeFaultSigns(signs=[orphan.id]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    [error] = _errors(caplog)
    assert str(orphan.id) in error.getMessage()
    assert "NOT_BOOKABLE" in error.getMessage()
    assert _infos(caplog) == []


async def test_an_orphan_with_no_sign_does_not_hide_one_with_a_sign_beside_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manual = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0, symbol="AAAUSDT")
    ours = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0, symbol="BBBUSDT")
    harness = Harness([manual, ours], fault_signs=FakeFaultSigns(signs=[ours.id]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    [error] = _errors(caplog)
    assert str(ours.id) in error.getMessage() and str(manual.id) not in error.getMessage()
    [info] = _infos(caplog)
    assert str(manual.id) in info.getMessage() and str(ours.id) not in info.getMessage()


@pytest.mark.parametrize(
    "kind", [DiscrepancyKind.NO_MATCHING_ALLOCATION, DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE]
)
async def test_a_failed_fault_sign_read_raises_and_announces_nothing_as_no_sign(
    caplog: pytest.LogCaptureFixture, kind: DiscrepancyKind
) -> None:
    row = _row(kind=kind, allocations=0)
    harness = Harness([row], fault_signs=FakeFaultSigns(fail=True))

    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError, match="fault-sign read"):
        await harness.run()

    assert _infos(caplog) == []


async def test_the_fault_sign_question_is_one_batch_about_the_never_bookable_rows_only() -> None:
    first = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0, symbol="AAAUSDT")
    second = _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE, symbol="BBBUSDT")
    other = _row()
    harness = Harness([first, other, second])

    await harness.run()

    assert harness.fault_signs.asked == [[first.id, second.id]]


async def test_a_manual_reduction_sends_no_error_no_reminder_and_leaves_its_id_in_the_info_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reduction = _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE)
    harness = Harness([reduction], fault_signs=FakeFaultSigns(signs=[]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        harness.clock.current = T0 + timedelta(seconds=REMINDER * 3)
        await harness.run()

    assert _errors(caplog) == []
    infos = _infos(caplog)
    assert [r.msg for r in infos] == [ROUTED_TO_USERS_TEMPLATE] * 2
    assert all(str(reduction.id) in r.getMessage() for r in infos)


async def test_a_reduction_with_a_sign_is_announced_and_reminded_as_before(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reduction = _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE)
    harness = Harness([reduction], fault_signs=FakeFaultSigns(signs=[reduction.id]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()
        [announced] = _errors(caplog)
        harness.clock.current = T0 + timedelta(seconds=REMINDER + 10)
        await harness.run()

    assert str(reduction.id) in announced.getMessage()
    assert "NOT_BOOKABLE" in announced.getMessage()
    assert len(_errors(caplog)) == 2, "the daily reminder still lists it"
    assert _infos(caplog) == []


async def test_a_reduction_beside_an_orphan_with_a_sign_hides_neither(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reduction = _row(kind=DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE, symbol="AAAUSDT")
    orphan = _row(kind=DiscrepancyKind.NO_MATCHING_ALLOCATION, allocations=0, symbol="BBBUSDT")
    harness = Harness([reduction, orphan], fault_signs=FakeFaultSigns(signs=[orphan.id]))

    with caplog.at_level(logging.DEBUG):
        await harness.run()

    [error] = _errors(caplog)
    assert str(orphan.id) in error.getMessage() and str(reduction.id) not in error.getMessage()
    [info] = _infos(caplog)
    assert str(reduction.id) in info.getMessage() and str(orphan.id) not in info.getMessage()
