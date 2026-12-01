"""Whether a delivery runs an opening (skipped-openings SO.2, owner approval L6).

``signal_deliveries.opens`` is true when the delivery runs the opening half of its
signal (``DeliveryHalves.OPEN`` or ``BOTH``). The skipped-openings statistic counts the
decided ones, and until now nothing stored it: the halves lived only in the
``delivery.process`` job's payload, which ``job_retention`` deletes a week after it ends.

The fan-out writes the column from here on. Existing rows are backfilled:

1. From the job's ``halves`` where the job still exists (``open`` and ``close_and_open``
   open; ``close`` does not).
2. Otherwise from the signal's kind, recomputed the way ``find_prior`` and
   ``PositionTransition.classify`` do: the prior signal of the same strategy and symbol
   (the latest with a smaller ``received_at``; none counts as 0).
   * 0 to a non-zero size is an opening: true.
   * A non-zero size to 0 is a close: false.
   * A sign flip is a reverse: true, unless the delivery's subscription had left
     (``subscriptions.left_at``, set when it moved ACTIVE to LEAVING) at or before the
     signal arrived, because a LEAVING seat gets the close half only. This is the one
     approximation: ``left_at`` is the only trace of when the seat stopped being ACTIVE.
   * Anything else (no move, or a move on the same side) is unclassifiable: false.

The column is NOT NULL once every row has a value, with no default, so a delivery written
without it fails loudly instead of being counted as "not an opening". The downgrade drops
the column and every value in it.

Revision ID: 0052
Revises: 0051
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FROM_THE_JOB = """
UPDATE signal_deliveries d
SET opens = j.payload ->> 'halves' IN ('open', 'close_and_open')
FROM jobs j
WHERE j.kind = 'delivery.process'
  AND j.payload ->> 'delivery_id' = d.id::text
  AND j.payload ->> 'halves' IS NOT NULL
"""

_FROM_THE_KIND = """
UPDATE signal_deliveries d
SET opens = CASE
    WHEN c.prior = 0 AND c.next <> 0 THEN true
    WHEN c.next = 0 THEN false
    WHEN (c.prior > 0 AND c.next < 0) OR (c.prior < 0 AND c.next > 0)
        THEN (c.left_at IS NULL OR c.left_at > c.received_at)
    ELSE false
END
FROM (
    SELECT
        d2.id AS delivery_id,
        s.position_size AS next,
        s.received_at AS received_at,
        sub.left_at AS left_at,
        COALESCE((
            SELECT p.position_size
            FROM signals p
            WHERE p.strategy_id = s.strategy_id
              AND p.symbol = s.symbol
              AND p.received_at < s.received_at
            ORDER BY p.received_at DESC
            LIMIT 1
        ), 0) AS prior
    FROM signal_deliveries d2
    JOIN signals s ON s.id = d2.signal_id
    JOIN subscriptions sub ON sub.id = d2.subscription_id
    WHERE d2.opens IS NULL
) c
WHERE d.id = c.delivery_id
"""


def upgrade() -> None:
    op.add_column("signal_deliveries", sa.Column("opens", sa.Boolean(), nullable=True))
    op.execute(sa.text(_FROM_THE_JOB))
    op.execute(sa.text(_FROM_THE_KIND))
    # A delivery the two passes could not reach (its signal or seat is gone) opens nothing.
    op.execute(sa.text("UPDATE signal_deliveries SET opens = false WHERE opens IS NULL"))
    op.alter_column("signal_deliveries", "opens", nullable=False)


def downgrade() -> None:
    op.drop_column("signal_deliveries", "opens")
