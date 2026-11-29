"""The markers of a reconciled close (manual-trading MT.5a, S6): the cause of its attempt and
the prefix of its fill ids. They are data contracts: ledger rows already written carry them."""

from strategy_manager.execution.domain.execution_attempt import ExecutionCause
from strategy_manager.execution.domain.fill import (
    RECONCILED_FILL_ID_PREFIX,
    REHEARSAL_FILL_ID_PREFIX,
)
from strategy_manager.execution.infrastructure.models import ExecutionAttemptRow


def test_the_cause_of_a_reconciled_close_is_named() -> None:
    assert ExecutionCause("RECONCILED") is ExecutionCause.RECONCILED


def test_the_prefix_is_the_data_contract_and_never_a_rehearsal_one() -> None:
    assert RECONCILED_FILL_ID_PREFIX == "reconciled-"
    assert not RECONCILED_FILL_ID_PREFIX.startswith(REHEARSAL_FILL_ID_PREFIX)
    assert not REHEARSAL_FILL_ID_PREFIX.startswith(RECONCILED_FILL_ID_PREFIX)


def test_the_model_check_takes_every_cause_the_enum_names() -> None:
    """The model mirrors the migration's CHECK: a cause the enum can write must be in it."""
    check = next(
        constraint
        for constraint in ExecutionAttemptRow.__table_args__
        if getattr(constraint, "name", None) == "ck_execution_attempts_cause"
    )
    text = str(check.sqltext)  # type: ignore[attr-defined]
    for cause in ExecutionCause:
        assert f"'{cause.value}'" in text
