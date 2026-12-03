"""The choice of what stays active when a plan lapses (openspec/changes/paid-plans, PP.4, D9).

During the grace a user may choose which of their active strategies and subscriptions to
others stay active when the plan falls back to Free:

* ``plan_choices``: one row per user. ``plan_until`` is the plan date the choice was made
  for; it is used only while it equals the user's current ``plan_until``, so renewing (a new
  date) or moving to Free (no date) leaves it unused without deleting anything.
  ``chosen_at`` is when it was saved.
* ``plan_choice_items``: what was active when the choice was saved, each item naming
  exactly one strategy or one subscription, and ``kept`` saying whether the choice keeps it
  or leaves it out (D11: once the grace is over, what was left out stops opening even with
  room under the limit). Deleting the choice, the strategy or the subscription deletes the
  item.

Upgrading changes nothing of a user and stores no choice. The choice is a setting of the
user's own strategies and subscriptions, which the privacy policy already names.

**Downgrade.** Drops both tables. Out of plan goes back to the oldest first, so what a
choice left out may open again until the user chooses again during a grace; nothing but
the choice itself is lost.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "plan_choices",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("chosen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_plan_choices"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_plan_choices_user"),
    )
    op.create_table(
        "plan_choice_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("strategy_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("subscription_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kept", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_plan_choice_items"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["plan_choices.user_id"],
            name="fk_plan_choice_items_choice",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.id"],
            name="fk_plan_choice_items_strategy",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name="fk_plan_choice_items_subscription",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "(strategy_id IS NULL) <> (subscription_id IS NULL)",
            name="ck_plan_choice_items_one_target",
        ),
        sa.UniqueConstraint("user_id", "strategy_id", name="uq_plan_choice_items_strategy"),
        sa.UniqueConstraint(
            "user_id", "subscription_id", name="uq_plan_choice_items_subscription"
        ),
    )


def downgrade() -> None:
    op.drop_table("plan_choice_items")
    op.drop_table("plan_choices")
