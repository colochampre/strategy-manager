"""``deposit.scan`` is only a recurring chain if something seeds it, watches it and runs it
(paid-plans PP.5c; mirrors ``test_access_seat_margin_wiring.py``).

A kind with no registered handler is FAILed on every claim, and a payment nobody reads looks
like a payment that has not arrived yet.
"""

import inspect

from strategy_manager.shared.application.job import JobKind
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.recurring_jobs import RECURRING_KINDS


def test_the_kind_is_one_of_the_seeded_recurring_chains() -> None:
    assert JobKind.DEPOSIT_SCAN in RECURRING_KINDS
    assert JobKind.DEPOSIT_SCAN.value == "deposit.scan"
    assert len(set(RECURRING_KINDS)) == len(RECURRING_KINDS)


def test_the_existing_chains_are_still_seeded() -> None:
    assert {
        JobKind.RESERVATION_SWEEP,
        JobKind.BALANCE_SYNC,
        JobKind.RECONCILIATION_SCAN,
        JobKind.JOBS_PURGE,
        JobKind.WATCHDOG_CHECK,
        JobKind.RECONCILIATION_PREPARE_BOOKING,
        JobKind.PROTECTIVE_STOP_WATCH,
        JobKind.ACCESS_SEAT_MARGIN,
    } <= set(RECURRING_KINDS)


def test_the_composition_root_registers_a_handler_for_it() -> None:
    from strategy_manager import main

    source = inspect.getsource(main.build_worker_runner)

    assert "JobKind.DEPOSIT_SCAN: handle_deposit_scan" in source


def test_the_handler_credits_through_the_one_credit_use_case_on_one_session() -> None:
    from strategy_manager import main

    source = inspect.getsource(main.build_worker_runner)
    body = source[source.index("async def handle_deposit_scan") :]
    body = body[: body.index("async def handle_watchdog_check")]

    assert "readers=deposit_readers_from_settings(settings)" in body
    assert "SqlAlchemyDepositScanStore(session)" in body
    assert "credit=CreditPayment(" in body
    assert "SqlAlchemyBillingStore(session), plan_prices(settings), session" in body
    assert "interval_seconds=settings.deposit_scan_interval_seconds" in body
    assert "await session.commit()" in body


def test_it_runs_every_five_minutes_by_default() -> None:
    assert Settings.model_fields["deposit_scan_interval_seconds"].default == 300.0
    assert Settings.model_fields["nodereal_api_key"].default is None
    assert Settings.model_fields["trongrid_api_key"].default is None
