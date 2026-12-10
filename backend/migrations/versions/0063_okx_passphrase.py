"""OKX in the schema, with its passphrase (okx OKX.2).

OKX signs every private request with a passphrase beside the API key and the
secret. ``exchange_credentials`` gains two nullable columns for it, sealed in the
same envelope as the key and the secret (same data key, same row context):

* ``api_passphrase_ciphertext`` and ``api_passphrase_nonce``.
* ``ck_exchange_credentials_passphrase_sealed_together``: both halves or neither.
* ``ck_exchange_credentials_passphrase_only_okx``: a passphrase is present exactly
  on an ``okx`` row, so no OKX key is stored that cannot sign, and no other
  exchange's key carries one.

Every ``ck_<table>_exchange`` CHECK, created by ``0017`` to ``0020`` with the
three exchanges of the time, is recreated with ``okx`` added. No row changes:
no existing row is OKX's, and every one stays without a passphrase.

**Downgrade.** Refuses while an OKX key is stored, active or not: dropping the
columns would lose a passphrase nothing can write again. With none, it drops the
two CHECKs and the two columns and recreates the exchange CHECKs without
``okx``; a pool, attempt, entry or strategy still naming ``okx`` makes that
recreation fail, and the transaction rolls back.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_TABLE = "exchange_credentials"
_SEALED_TOGETHER = "ck_exchange_credentials_passphrase_sealed_together"
_ONLY_OKX = "ck_exchange_credentials_passphrase_only_okx"

# Every table whose ``exchange`` column carries ``ck_<table>_exchange``.
_EXCHANGE_TABLES = (
    "capital_pools",
    "pool_balance_snapshots",
    "strategies",
    "reservations",
    "execution_attempts",
    "ledger_entries",
    "reconciliation_discrepancies",
)
_WITH_OKX = "exchange IN ('pionex','bybit','binance','okx')"
_WITHOUT_OKX = "exchange IN ('pionex','bybit','binance')"

_REFUSE_WHILE_OKX_KEYS = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM exchange_credentials WHERE exchange = 'okx') THEN
        RAISE EXCEPTION 'downgrade refused: OKX keys are stored, and dropping the '
            'passphrase columns would lose their passphrases';
    END IF;
END
$$;
"""


def _recreate_exchange_checks(condition: str) -> None:
    for table in _EXCHANGE_TABLES:
        name = f"ck_{table}_exchange"
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("api_passphrase_ciphertext", sa.LargeBinary(), nullable=True))
    op.add_column(_TABLE, sa.Column("api_passphrase_nonce", sa.LargeBinary(), nullable=True))
    op.create_check_constraint(
        _SEALED_TOGETHER,
        _TABLE,
        "(api_passphrase_ciphertext IS NULL) = (api_passphrase_nonce IS NULL)",
    )
    op.create_check_constraint(
        _ONLY_OKX,
        _TABLE,
        "(exchange = 'okx') = (api_passphrase_ciphertext IS NOT NULL)",
    )
    _recreate_exchange_checks(_WITH_OKX)


def downgrade() -> None:
    op.execute(_REFUSE_WHILE_OKX_KEYS)
    _recreate_exchange_checks(_WITHOUT_OKX)
    op.drop_constraint(_ONLY_OKX, _TABLE, type_="check")
    op.drop_constraint(_SEALED_TOGETHER, _TABLE, type_="check")
    op.drop_column(_TABLE, "api_passphrase_nonce")
    op.drop_column(_TABLE, "api_passphrase_ciphertext")
