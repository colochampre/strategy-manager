"""The seat survey (openspec/changes/paid-plans, PP.2, D8).

The seat margin job already reads the Cloudflare Access seats every few minutes, so it
keeps what it read, and ``/users`` reads that instead of calling Cloudflare:

* ``user_seats``: one row per user. Whether they hold a seat, the last sign-in Cloudflare
  reported (``NULL`` when it reports none), and for a seat lost, when and why:
  ``MARGIN`` when the job freed it, ``EXPIRED`` when it went on its own. A date and a
  reason come together, and a held seat has neither. ``observed_at`` is the survey that
  wrote the row.
* ``seat_surveys``: the survey as a whole, one row: when it was observed and how many
  seats were held.

Nothing is backfilled: the first run of the job fills both. It stores something new about
each user, which the privacy policy says (D8).

**Downgrade.** Drops both tables. They hold a cache of what Cloudflare reports, rebuilt by
the next run, so nothing is lost that the job cannot read again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_seats",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("held", sa.Boolean(), nullable=False),
        sa.Column("last_sign_in", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lost_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lost_reason", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_user_seats"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_seats_user"),
        sa.CheckConstraint(
            "lost_reason IN ('MARGIN', 'EXPIRED')", name="ck_user_seats_lost_reason"
        ),
        sa.CheckConstraint(
            "(lost_at IS NULL) = (lost_reason IS NULL)", name="ck_user_seats_lost_whole"
        ),
        sa.CheckConstraint(
            "NOT held OR lost_at IS NULL", name="ck_user_seats_held_has_no_loss"
        ),
    )
    op.create_table(
        "seat_surveys",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("held", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_seat_surveys"),
        sa.CheckConstraint("id = 1", name="ck_seat_surveys_single_row"),
        sa.CheckConstraint("held >= 0", name="ck_seat_surveys_held"),
    )


def downgrade() -> None:
    op.drop_table("seat_surveys")
    op.drop_table("user_seats")
