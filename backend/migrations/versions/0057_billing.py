"""The balance, its ledger and the renewal settings (paid-plans PP.5a, D14-D16, D20).

* ``billing_accounts`` keeps, per user, the balance of USDT payments (never below zero),
  the renewal settings (off by default, a month as its period, optionally the lower plan
  the next renewal buys) and the one purchase armed to be made when the balance covers it.
  The row is created the first time something needs it, and is the lock every billing
  operation of the user takes first.
* ``billing_entries`` is the ledger of the balance, append-only like ``ledger_entries``: a
  payment adds (positive amount), a purchase subtracts (negative), a move up subtracts
  nothing (zero). Each row keeps the balance after it. A payment names its network and
  transaction, and one transaction is credited once (unique on both). ``seq`` orders rows
  that share an instant.
* Upgrading stores nothing for any user.

**Downgrade.** Drops both tables and the append-only guard: the balances and every payment
recorded are lost, so it is meant for a database that never saw a payment.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APPEND_ONLY_FUNCTION = "fn_billing_entries_append_only"


def upgrade() -> None:
    op.create_table(
        "billing_accounts",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("balance", sa.Numeric(38, 18), server_default="0", nullable=False),
        sa.Column("auto_renew", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("renewal_period", sa.Text(), server_default="MONTH", nullable=False),
        sa.Column("renewal_plan", sa.Text(), nullable=True),
        sa.Column("armed_plan", sa.Text(), nullable=True),
        sa.Column("armed_period", sa.Text(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_billing_accounts"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_billing_accounts_user", ondelete="CASCADE"
        ),
        sa.CheckConstraint("balance >= 0", name="ck_billing_accounts_balance"),
        sa.CheckConstraint(
            "renewal_period IN ('MONTH', 'YEAR')", name="ck_billing_accounts_renewal_period"
        ),
        sa.CheckConstraint(
            "renewal_plan IS NULL OR renewal_plan IN ('PRO', 'PREMIUM')",
            name="ck_billing_accounts_renewal_plan",
        ),
        sa.CheckConstraint(
            "(armed_plan IS NULL) = (armed_period IS NULL)",
            name="ck_billing_accounts_armed_together",
        ),
        sa.CheckConstraint(
            "armed_plan IS NULL OR armed_plan IN ('PRO', 'PREMIUM')",
            name="ck_billing_accounts_armed_plan",
        ),
        sa.CheckConstraint(
            "armed_period IS NULL OR armed_period IN ('MONTH', 'YEAR')",
            name="ck_billing_accounts_armed_period",
        ),
    )
    op.create_table(
        "billing_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("balance_after", sa.Numeric(38, 18), nullable=False),
        sa.Column("plan", sa.Text(), nullable=True),
        sa.Column("period", sa.Text(), nullable=True),
        sa.Column("plan_until_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column("plan_until_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("automatic", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("network", sa.Text(), nullable=True),
        sa.Column("tx_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_billing_entries"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_billing_entries_user"),
        sa.CheckConstraint(
            "kind IN ('PAYMENT', 'PURCHASE', 'MOVE_UP')", name="ck_billing_entries_kind"
        ),
        sa.CheckConstraint(
            "(kind = 'PAYMENT' AND amount > 0) OR (kind = 'PURCHASE' AND amount < 0)"
            " OR (kind = 'MOVE_UP' AND amount = 0)",
            name="ck_billing_entries_amount_sign",
        ),
        sa.CheckConstraint("balance_after >= 0", name="ck_billing_entries_balance_after"),
        sa.CheckConstraint(
            "plan IS NULL OR plan IN ('PRO', 'PREMIUM')", name="ck_billing_entries_plan"
        ),
        sa.CheckConstraint(
            "period IS NULL OR period IN ('MONTH', 'YEAR')", name="ck_billing_entries_period"
        ),
        sa.CheckConstraint(
            "kind = 'PAYMENT' OR (plan IS NOT NULL AND period IS NOT NULL)",
            name="ck_billing_entries_plan_bought",
        ),
        sa.CheckConstraint(
            "(network IS NULL) = (tx_id IS NULL) AND (network IS NULL OR kind = 'PAYMENT')",
            name="ck_billing_entries_payment_tx",
        ),
        sa.UniqueConstraint("seq", name="uq_billing_entries_seq"),
        sa.UniqueConstraint("network", "tx_id", name="uq_billing_entries_network_tx"),
    )
    op.create_index(
        "ix_billing_entries_user_created_at", "billing_entries", ["user_id", "created_at"]
    )
    op.execute(
        f"""
        CREATE FUNCTION {_APPEND_ONLY_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'billing_entries is append-only: % is not permitted', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER trg_billing_entries_no_update_delete
            BEFORE UPDATE OR DELETE ON billing_entries
            FOR EACH ROW EXECUTE FUNCTION {_APPEND_ONLY_FUNCTION}();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_billing_entries_no_update_delete ON billing_entries")
    op.execute(f"DROP FUNCTION IF EXISTS {_APPEND_ONLY_FUNCTION}()")
    op.drop_index("ix_billing_entries_user_created_at", table_name="billing_entries")
    op.drop_table("billing_entries")
    op.drop_table("billing_accounts")
