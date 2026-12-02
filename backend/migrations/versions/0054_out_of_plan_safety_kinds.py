"""The two safety event kinds of an opening refused for the plan (paid-plans PP.3b, S4).

An opening on a strategy that ranks past its author's plan, or on a subscription that
ranks past its subscriber's, is refused and recorded as ``OPENING_REFUSED_STRATEGY_OUT_OF_PLAN``
or ``OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN``. This widens ``ck_safety_events_kind``
(0047) with both. Nothing is backfilled: no opening has been refused for the plan yet.

**Downgrade.** Refuses while a safety event of either new kind exists: restoring the
0047 check would orphan it. With none, it restores the 0047 check.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EVENTS_TABLE = "safety_events"
_KIND_CHECK = "ck_safety_events_kind"
_KINDS_0047 = (
    "STOP_FIRED",
    "STOP_FAILED_CLOSED",
    "STRATEGY_STOPPED_CLOSED",
    "MANUAL_CLOSE",
    "OPENING_REFUSED_LEVERAGE_CAP",
    "OPENING_REFUSED_ACCOUNT_SUSPENDED",
    "OPENING_REFUSED_AUTHOR_SUSPENDED",
)
_NEW_KINDS = (
    "OPENING_REFUSED_STRATEGY_OUT_OF_PLAN",
    "OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN",
)


def _replace_kind_check(kinds: tuple[str, ...]) -> None:
    quoted = ", ".join(f"'{kind}'" for kind in kinds)
    op.drop_constraint(_KIND_CHECK, _EVENTS_TABLE, type_="check")
    op.create_check_constraint(_KIND_CHECK, _EVENTS_TABLE, f"kind IN ({quoted})")


def upgrade() -> None:
    _replace_kind_check(_KINDS_0047 + _NEW_KINDS)


def downgrade() -> None:
    refusals = (
        op.get_bind()
        .execute(
            sa.text(f"SELECT count(*) FROM {_EVENTS_TABLE} WHERE kind IN :kinds").bindparams(
                sa.bindparam("kinds", _NEW_KINDS, expanding=True)
            )
        )
        .scalar_one()
    )
    if refusals:
        raise RuntimeError(
            f"Refusing to downgrade 0054: {refusals} safety event(s) record an opening "
            "refused for the plan. Restoring the 0047 check would orphan them."
        )
    _replace_kind_check(_KINDS_0047)
