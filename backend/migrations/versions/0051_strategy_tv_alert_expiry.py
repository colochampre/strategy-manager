"""A strategy's TradingView alert expiry date (manual-trading MT.1, owner approval L17).

``strategies.tv_alert_expires_on`` is the calendar day on which the author's TradingView
alert stops sending signals, as the author typed it. Nullable: most strategies carry none.
It is the author's own note, never read by the webhook, and never shown to anyone else.

No row is touched. The downgrade drops the column and the dates in it, which nothing else
refers to.

Revision ID: 0051
Revises: 0050
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategies", sa.Column("tv_alert_expires_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("strategies", "tv_alert_expires_on")
