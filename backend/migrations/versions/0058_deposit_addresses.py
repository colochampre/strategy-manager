"""The deposit addresses (paid-plans PP.5b, S7, D16, D21).

* ``deposit_addresses`` keeps, per user and network, the address derived for them and the
  BIP32 index it came from. A user has one address per network, an index is given once per
  network, and an address belongs to one user. The network is ``TRON`` or ``BSC``; the index
  is a non-hardened one (below 2^31), since a public key cannot derive any other.
* The address is stored when it is assigned, so the scanner (PP.5c) reads it rather than
  deriving it again, and replacing an extended key later leaves the addresses already given
  as they are.
* A row is never changed or deleted: the address can sit in an exchange's list of allowed
  withdrawal addresses, and an index is never reused. A trigger refuses UPDATE and DELETE,
  as ``billing_entries`` does.
* Upgrading stores nothing for any user.

**Downgrade.** Drops the table and its guard: every address assigned is lost, and the money
sent to one stays behind at an address nothing here lists, so it is meant for a database that
never gave one to a user.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APPEND_ONLY_FUNCTION = "fn_deposit_addresses_append_only"


def upgrade() -> None:
    op.create_table(
        "deposit_addresses",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("network", sa.Text(), nullable=False),
        sa.Column("index", sa.BigInteger(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_deposit_addresses"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_deposit_addresses_user"),
        sa.CheckConstraint("network IN ('TRON', 'BSC')", name="ck_deposit_addresses_network"),
        sa.CheckConstraint(
            '"index" >= 0 AND "index" < 2147483648', name="ck_deposit_addresses_index"
        ),
        sa.UniqueConstraint("user_id", "network", name="uq_deposit_addresses_user_network"),
        sa.UniqueConstraint("network", "index", name="uq_deposit_addresses_network_index"),
        sa.UniqueConstraint("network", "address", name="uq_deposit_addresses_network_address"),
    )
    op.execute(
        f"""
        CREATE FUNCTION {_APPEND_ONLY_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'deposit_addresses is append-only: % is not permitted', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER trg_deposit_addresses_no_update_delete
            BEFORE UPDATE OR DELETE ON deposit_addresses
            FOR EACH ROW EXECUTE FUNCTION {_APPEND_ONLY_FUNCTION}();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_deposit_addresses_no_update_delete ON deposit_addresses")
    op.execute(f"DROP FUNCTION IF EXISTS {_APPEND_ONLY_FUNCTION}()")
    op.drop_table("deposit_addresses")
