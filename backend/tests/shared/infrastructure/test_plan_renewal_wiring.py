"""``plan.renewal`` is only a recurring chain if something seeds it, watches it and runs it
(paid-plans PP.5d; mirrors ``test_deposit_scan_wiring.py``).

A kind with no registered handler is FAILed on every claim, and a renewal nobody runs looks
like a renewal that is not due yet: the plan lapses into its grace with the money in the
balance.
"""

import inspect

from strategy_manager.shared.application.job import JobKind
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.recurring_jobs import RECURRING_KINDS


def test_the_kind_is_one_of_the_seeded_recurring_chains() -> None:
    assert JobKind.PLAN_RENEWAL in RECURRING_KINDS
    assert JobKind.PLAN_RENEWAL.value == "plan.renewal"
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
        JobKind.DEPOSIT_SCAN,
    } <= set(RECURRING_KINDS)


def test_the_composition_root_registers_a_handler_for_it() -> None:
    from strategy_manager import main

    source = inspect.getsource(main.build_worker_runner)

    assert "JobKind.PLAN_RENEWAL: handle_plan_renewal" in source


def test_the_handler_renews_each_user_in_a_session_of_its_own() -> None:
    from strategy_manager import main

    source = inspect.getsource(main.build_worker_runner)
    body = source[source.index("async def handle_plan_renewal") :]
    body = body[: body.index("async def handle_watchdog_check")]

    # One session per user, from the factory: the run lists the candidates and renews each
    # in its own transaction, never all of them on the queue's session.
    assert "SqlAlchemyPlanRenewals(factory, plan_prices(settings))" in body
    assert "interval_seconds=settings.plan_renewal_interval_seconds" in body
    assert "await session.commit()" in body


def test_it_runs_every_five_minutes_by_default() -> None:
    assert Settings.model_fields["plan_renewal_interval_seconds"].default == 300.0
