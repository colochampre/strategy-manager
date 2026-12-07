"""The renewal not done joins the ledger (paid-plans PP.5d, D24).

* ``billing_entries.kind`` takes ``RENEWAL_NOT_DONE``: the row a renewal that the balance did
  not cover leaves. It moves nothing, so its amount is exactly zero; it keeps the plan and
  period it would have bought, and the balance of that moment in ``balance_after``.
* ``armed_price`` is the column that keeps a payment's armed price (0059). The row keeps the
  price it would have drawn there, so its notice never changes with a later price setting. The
  check lets either kind carry it, always with a plan and a period and positive.
* ``ck_billing_entries_payment_tx`` is unchanged: a network and a transaction stay on a
  payment alone.
* Upgrading stores nothing and changes no row.

**Downgrade.** Puts the 0057 and 0059 checks back, and refuses while a ``RENEWAL_NOT_DONE``
row exists: the ledger is append-only, and the old kind check would orphan it. Delete nothing;
a database that has recorded one cannot go back below 0060.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "billing_entries"

_KIND_NEW = "kind IN ('PAYMENT', 'PURCHASE', 'MOVE_UP', 'RENEWAL_NOT_DONE')"
_KIND_OLD = "kind IN ('PAYMENT', 'PURCHASE', 'MOVE_UP')"
_SIGN_NEW = (
    "(kind = 'PAYMENT' AND amount > 0) OR (kind = 'PURCHASE' AND amount < 0)"
    " OR (kind = 'MOVE_UP' AND amount = 0) OR (kind = 'RENEWAL_NOT_DONE' AND amount = 0)"
)
_SIGN_OLD = (
    "(kind = 'PAYMENT' AND amount > 0) OR (kind = 'PURCHASE' AND amount < 0)"
    " OR (kind = 'MOVE_UP' AND amount = 0)"
)
_PRICE_NEW = (
    "armed_price IS NULL OR (kind IN ('PAYMENT', 'RENEWAL_NOT_DONE') "
    "AND plan IS NOT NULL AND period IS NOT NULL AND armed_price > 0)"
)
_PRICE_OLD = (
    "armed_price IS NULL OR "
    "(kind = 'PAYMENT' AND plan IS NOT NULL AND period IS NOT NULL AND armed_price > 0)"
)


def _replace(kind: str, sign: str, price: str) -> None:
    for name, expression in (
        ("ck_billing_entries_kind", kind),
        ("ck_billing_entries_amount_sign", sign),
        ("ck_billing_entries_armed_price", price),
    ):
        op.drop_constraint(name, _TABLE, type_="check")
        op.create_check_constraint(name, _TABLE, expression)


def upgrade() -> None:
    _replace(_KIND_NEW, _SIGN_NEW, _PRICE_NEW)


def downgrade() -> None:
    found = op.get_bind().exec_driver_sql(
        "SELECT count(*) FROM billing_entries WHERE kind = 'RENEWAL_NOT_DONE'"
    )
    if found.scalar_one():
        raise RuntimeError(
            "billing_entries holds RENEWAL_NOT_DONE rows, which the ledger's append-only "
            "guard keeps: the 0059 kind check would orphan them, so 0060 is not downgraded"
        )
    _replace(_KIND_OLD, _SIGN_OLD, _PRICE_OLD)
