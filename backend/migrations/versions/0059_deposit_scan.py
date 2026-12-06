"""Where each network's deposit scan stopped (paid-plans PP.5c, S7, D22).

* ``deposit_scan_cursors`` keeps, per network, the last block the scan read. BNB Chain is read
  by block range, so the next run starts after this block; a cursor moves forward only once
  the credits of the range read are committed. TRON is read per address and keeps no cursor
  yet, but the table is ready for either network.
* One row per network (its primary key), and the network is ``TRON`` or ``BSC``. A block is
  never negative.
* Upgrading stores nothing: the first scan of a network starts a bounded lookback behind its
  latest finalized block.
* ``billing_entries.armed_price``: the price of the armed purchase a payment found when it
  arrived, kept beside its ``plan`` and ``period`` so the payment's notice never changes
  when a price setting does. It is set only on a ``PAYMENT`` that has a plan and a period,
  and is positive. It is nullable and never backfilled: a payment written before it has no
  price recorded.

**Downgrade.** Drops the column and the table. The next scan would start the lookback again,
and a transfer older than it would no longer be found, so it is meant for a database that
never scanned.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "deposit_scan_cursors",
        sa.Column("network", sa.Text(), nullable=False),
        sa.Column("last_block", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("network", name="pk_deposit_scan_cursors"),
        sa.CheckConstraint("network IN ('TRON', 'BSC')", name="ck_deposit_scan_cursors_network"),
        sa.CheckConstraint("last_block >= 0", name="ck_deposit_scan_cursors_block"),
    )
    op.add_column(
        "billing_entries", sa.Column("armed_price", sa.Numeric(38, 18), nullable=True)
    )
    op.create_check_constraint(
        "ck_billing_entries_armed_price",
        "billing_entries",
        "armed_price IS NULL OR "
        "(kind = 'PAYMENT' AND plan IS NOT NULL AND period IS NOT NULL AND armed_price > 0)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_billing_entries_armed_price", "billing_entries", type_="check")
    op.drop_column("billing_entries", "armed_price")
    op.drop_table("deposit_scan_cursors")
