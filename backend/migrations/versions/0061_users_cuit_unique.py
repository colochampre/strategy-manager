"""One live account per CUIT (account-uniqueness AU.1, S1).

``users.cuit`` was only shape-checked. A unique index makes a second live account
with the same CUIT impossible. A deleted account holds ``cuit IS NULL``
(``ck_users_deleted_names_nobody``) and NULLs never collide in a unique index, so
the index needs no partial predicate and a deleted account frees its CUIT.

**Downgrade.** Drops the index only; no row changes.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_TABLE = "users"
_INDEX = "ux_users_cuit"


def upgrade() -> None:
    op.create_index(_INDEX, _TABLE, ["cuit"], unique=True)


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
