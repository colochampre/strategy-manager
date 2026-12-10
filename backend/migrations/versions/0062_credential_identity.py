"""One user per exchange account (account-uniqueness AU.2, S2).

``exchange_credentials`` gains what identifies the exchange account a key belongs
to, so a second user cannot link the same account:

* ``api_key_fingerprint``: the hex HMAC-SHA256 of the API key under the server's
  own secret (``CREDENTIAL_FINGERPRINT_KEY``), never the key.
* ``exchange_account_id``: the venue's own id of the account (Bybit's ``userID``).

Both are nullable. A row saved before this migration carries neither until
``scripts/backfill_credential_identity.py`` runs (S3), and a venue that names no
account leaves the second NULL. Two partial unique indexes, each ``WHERE is_active``
and the column not null, make a second ACTIVE row with the same value on one
exchange impossible. NULLs never collide, a deactivated row frees its values, and
another exchange is another account. No row is changed.

**Downgrade.** Drops both indexes and both columns; the values they held are lost
and are written again by the backfill.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_TABLE = "exchange_credentials"
_FINGERPRINT_INDEX = "ux_exchange_credentials_active_key_fingerprint"
_ACCOUNT_INDEX = "ux_exchange_credentials_active_exchange_account"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("api_key_fingerprint", sa.Text(), nullable=True))
    op.add_column(_TABLE, sa.Column("exchange_account_id", sa.Text(), nullable=True))
    op.create_index(
        _FINGERPRINT_INDEX,
        _TABLE,
        ["exchange", "api_key_fingerprint"],
        unique=True,
        postgresql_where=sa.text("is_active AND api_key_fingerprint IS NOT NULL"),
    )
    op.create_index(
        _ACCOUNT_INDEX,
        _TABLE,
        ["exchange", "exchange_account_id"],
        unique=True,
        postgresql_where=sa.text("is_active AND exchange_account_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(_ACCOUNT_INDEX, table_name=_TABLE)
    op.drop_index(_FINGERPRINT_INDEX, table_name=_TABLE)
    op.drop_column(_TABLE, "exchange_account_id")
    op.drop_column(_TABLE, "api_key_fingerprint")
