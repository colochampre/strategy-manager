"""BingX in the schema (bingx BX.2).

Every ``ck_<table>_exchange`` CHECK, last recreated by ``0063`` with four
exchanges, is recreated with ``bingx`` added. No row changes. BingX signs with a
key and a secret only, so ``exchange_credentials`` needs no new column, and its
``exchange`` column carries no such CHECK.

**Downgrade.** Refuses while a BingX key is stored, active or not: it would
leave a key for an exchange the schema no longer knows. With none, it recreates
the exchange CHECKs without ``bingx``; a pool, attempt, entry or strategy still
naming ``bingx`` makes that recreation fail, and the transaction rolls back.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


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
_WITH_BINGX = "exchange IN ('pionex','bybit','binance','okx','bingx')"
_WITHOUT_BINGX = "exchange IN ('pionex','bybit','binance','okx')"

_REFUSE_WHILE_BINGX_KEYS = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM exchange_credentials WHERE exchange = 'bingx') THEN
        RAISE EXCEPTION 'downgrade refused: BingX keys are stored, and the schema '
            'would no longer know their exchange';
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
    _recreate_exchange_checks(_WITH_BINGX)


def downgrade() -> None:
    op.execute(_REFUSE_WHILE_BINGX_KEYS)
    _recreate_exchange_checks(_WITHOUT_BINGX)
