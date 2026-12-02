"""The plan of a user, and the record of every plan assigned (openspec/changes/paid-plans, PP.3a).

``users.plan`` is ``FREE``, ``PRO`` or ``PREMIUM``. A plan other than Free runs until
``users.plan_until``; Free has no date (S5). Everyone starts on Free: nothing is
backfilled, since nobody holds a plan yet.

``plan_assignments`` records each plan the admin assigns by hand until payment exists
(D6): to whom, which plan, until when, by whom and when. A move back to Free is
recorded too, with no date.

**Downgrade.** Refuses while anyone holds a plan other than Free, since dropping the
column would take it away without a word, and while any assignment is recorded, since
dropping the table would erase the record. With neither, it drops both.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLANS = "plan IN ('FREE', 'PRO', 'PREMIUM')"
# Free has no end date; any other plan has one.
_DATE_RULE = "(plan = 'FREE') = (plan_until IS NULL)"


def upgrade() -> None:
    op.add_column("users", sa.Column("plan", sa.Text(), nullable=False, server_default="FREE"))
    op.add_column("users", sa.Column("plan_until", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("ck_users_plan", "users", _PLANS)
    op.create_check_constraint("ck_users_plan_until", "users", _DATE_RULE)

    op.create_table(
        "plan_assignments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_plan_assignments_user"),
            nullable=False,
        ),
        sa.Column("plan", sa.Text(), nullable=False),
        sa.Column("plan_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "assigned_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_plan_assignments_assigned_by"),
            nullable=False,
        ),
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(_PLANS, name="ck_plan_assignments_plan"),
        sa.CheckConstraint(_DATE_RULE, name="ck_plan_assignments_plan_until"),
    )
    op.create_index(
        "ix_plan_assignments_user_assigned_at", "plan_assignments", ["user_id", "assigned_at"]
    )


def downgrade() -> None:
    bind = op.get_bind()
    paid = bind.execute(sa.text("SELECT count(*) FROM users WHERE plan <> 'FREE'")).scalar_one()
    if paid:
        raise RuntimeError(
            f"Refusing to downgrade 0053: {paid} user(s) hold a plan other than Free. "
            "Dropping the column would take it away without a word."
        )
    recorded = bind.execute(sa.text("SELECT count(*) FROM plan_assignments")).scalar_one()
    if recorded:
        raise RuntimeError(
            f"Refusing to downgrade 0053: {recorded} plan assignment(s) are recorded. "
            "Dropping the table would erase the record."
        )
    op.drop_index("ix_plan_assignments_user_assigned_at", table_name="plan_assignments")
    op.drop_table("plan_assignments")
    op.drop_constraint("ck_users_plan_until", "users", type_="check")
    op.drop_constraint("ck_users_plan", "users", type_="check")
    op.drop_column("users", "plan_until")
    op.drop_column("users", "plan")
