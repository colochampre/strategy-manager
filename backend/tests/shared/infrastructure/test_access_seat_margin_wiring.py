"""``access.seat_margin`` is only a recurring chain if something seeds it, watches it and
runs it (paid-plans PP.1; mirrors ``test_protective_stop_watch_wiring.py``).

A kind with no registered handler is FAILed on every claim, and a margin that is not
kept looks like one that is until the 50th seat blocks a sign-in.
"""

import inspect

from strategy_manager.shared.application.job import JobKind
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.recurring_jobs import RECURRING_KINDS


def test_the_kind_is_one_of_the_seeded_recurring_chains() -> None:
    assert JobKind.ACCESS_SEAT_MARGIN in RECURRING_KINDS


def test_the_existing_chains_are_still_seeded() -> None:
    assert {
        JobKind.RESERVATION_SWEEP,
        JobKind.BALANCE_SYNC,
        JobKind.RECONCILIATION_SCAN,
        JobKind.JOBS_PURGE,
        JobKind.WATCHDOG_CHECK,
        JobKind.RECONCILIATION_PREPARE_BOOKING,
        JobKind.PROTECTIVE_STOP_WATCH,
    } <= set(RECURRING_KINDS)
    assert len(set(RECURRING_KINDS)) == len(RECURRING_KINDS)


def test_the_composition_root_registers_a_handler_for_it() -> None:
    from strategy_manager import main

    source = inspect.getsource(main.build_worker_runner)

    assert "JobKind.ACCESS_SEAT_MARGIN: handle_access_seat_margin" in source


def test_the_handler_is_built_from_the_settings_with_the_admin_freed_last() -> None:
    from strategy_manager import main

    source = inspect.getsource(main.build_worker_runner)
    body = source[source.index("async def handle_access_seat_margin") :]
    body = body[: body.index("handlers: Mapping")]

    assert "seats=access_seats_from_settings(settings)" in body
    assert "survey=SqlAlchemySeatSurvey(session)" in body
    assert "limit=settings.access_seat_limit" in body
    assert "margin=settings.access_seat_margin" in body
    assert "freed_last=frozenset({settings.admin_email})" in body
    assert "interval_seconds=settings.access_seat_margin_interval_seconds" in body


def test_the_defaults_are_fifty_seats_two_free_every_ten_minutes() -> None:
    fields = Settings.model_fields

    assert fields["access_seat_limit"].default == 50
    assert fields["access_seat_margin"].default == 2
    assert fields["access_seat_margin_interval_seconds"].default == 600.0
    assert fields["cloudflare_api_token"].default == ""
    assert fields["cloudflare_account_id"].default == ""
