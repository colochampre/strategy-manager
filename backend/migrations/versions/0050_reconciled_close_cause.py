"""The cause ``RECONCILED`` of an execution attempt (manual-trading MT.5a, S6).

``execution_attempts.cause`` says what asked for the attempt (migration ``0043``). A fifth
cause joins ``SIGNAL``, ``STOP``, ``SAFETY_CLOSE`` and ``MANUAL``:

* ``RECONCILED``: the venue was found flat while the ledger still held the position, no real
  fill could book it, and the system closed the ledger's side itself, at an estimated price.
  No order was sent. Its ledger rows carry an ``exchange_fill_id`` that starts with
  ``reconciled-``, which is how a reader tells the estimate from a real fill.

Only ``ck_execution_attempts_cause`` changes. No row is touched, and the other four causes stay
valid.

**Downgrade.** Refuses (raises, changing nothing) while a ``RECONCILED`` attempt exists, naming
the count: it has ledger rows behind it, and the append-only ledger forbids discarding that
history. There is no force flag. Otherwise it restores ``0043``'s constraint exactly.

Rehearsed on a copy of production before production migrates (CLAUDE.md, Testing).

Revision ID: 0050
Revises: 0049
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ATTEMPTS = "execution_attempts"
_CAUSE_CHECK = "ck_execution_attempts_cause"
_OLD_CAUSES = ("SIGNAL", "STOP", "SAFETY_CLOSE", "MANUAL")
_NEW_CAUSES = (*_OLD_CAUSES, "RECONCILED")


def _in_list(causes: Sequence[str]) -> str:
    return "cause IN (" + ", ".join(f"'{cause}'" for cause in causes) + ")"


def upgrade() -> None:
    op.drop_constraint(_CAUSE_CHECK, _ATTEMPTS, type_="check")
    op.create_check_constraint(_CAUSE_CHECK, _ATTEMPTS, _in_list(_NEW_CAUSES))


def downgrade() -> None:
    reconciled = (
        op.get_bind()
        .execute(
            sa.text(f"SELECT count(*) FROM {_ATTEMPTS} WHERE cause = 'RECONCILED'")  # noqa: S608
        )
        .scalar_one()
    )
    if reconciled:
        raise RuntimeError(
            f"{reconciled} execution_attempts row(s) carry the cause RECONCILED, which the "
            "pre-0050 shape cannot represent. They have ledger rows behind them, and the "
            "append-only ledger forbids discarding that history, so this downgrade offers "
            "no force flag."
        )
    op.drop_constraint(_CAUSE_CHECK, _ATTEMPTS, type_="check")
    op.create_check_constraint(_CAUSE_CHECK, _ATTEMPTS, _in_list(_OLD_CAUSES))
