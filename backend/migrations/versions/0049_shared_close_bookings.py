"""The booking of a close shared by several allocations (manual-trading MT.3, S4).

A flat venue under several open allocations is one close at the venue, but the ledger
books a close per allocation, each taking its own net. Until now the schema refused it in
two places; this migration makes room, and nothing else.

* ``booking_proposal_shares`` holds, for a proposal that closes SEVERAL allocations, the
  part of each frozen fill that closes each one: proposal, allocation, strategy, fill id,
  quantity and fee. A proposal that closes one allocation has none, as before. The key is
  ``(proposal_id, allocation_id, exchange_fill_id)``: one fill is shared to one allocation
  at most once. ``quantity > 0`` and ``fee >= 0`` are checked (a share of zero is never
  written; the split refuses a fee below zero), the proposal, the allocation and the
  strategy must exist, and deleting the proposal takes its shares. Like
  ``fk_booking_proposals_strategy``, the strategy and allocation keys carry no cascade: a
  share is part of what was booked.
* ``ck_booking_proposals_single_allocation`` ("exactly one observed allocation, and it is
  the booked one") becomes ``ck_booking_proposals_allocation_observed``: there is at least
  one, and the proposal's own ``allocation_id`` is one of them. For a shared proposal
  ``allocation_id`` and ``strategy_id`` name the FIRST allocation (lowest id), which keeps
  every reader of the single-allocation shape working. That the shares name EXACTLY the
  observed allocations is the application's rule, enforced where a proposal is written and
  again where it is approved: a CHECK cannot see another table.
* ``ux_ledger_exchange_fill`` gains ``allocation_id``: ``(user_id, exchange, venue,
  exchange_fill_id, allocation_id)``. One venue fill that closed several allocations is
  booked as one ledger row per allocation, each carrying the venue's own fill id; the same
  fill is still never written twice for the same allocation. Whether a fill is "recorded"
  stays a question about the id alone: any row carrying it, whichever allocation it names.

No existing row changes: the new table starts empty, and the two replaced constraints are
looser than the ones they replace, so every row that satisfied them still does.

**Downgrade.** Refuses (raises, changing nothing) while a shared proposal exists or a fill
id is recorded under two allocations: restoring the old constraints would fail on them, and
dropping the shares would erase what a proposal says it booked. Otherwise it drops the
table and restores ``0048``'s CHECK and ledger constraint exactly. The ledger is
append-only, so the fix-forward plan once a shared close is booked is to keep this revision.

Revision ID: 0049
Revises: 0048
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SHARES = "booking_proposal_shares"
_PROPOSALS = "booking_proposals"
_LEDGER = "ledger_entries"
_LEDGER_UNIQUE = "ux_ledger_exchange_fill"
_OLD_CHECK = "ck_booking_proposals_single_allocation"
_NEW_CHECK = "ck_booking_proposals_allocation_observed"

# 0023, verbatim: exactly one observed allocation, and it is the one being booked.
_SINGLE_ALLOCATION = (
    "cardinality(observed_allocation_ids) = 1 "
    "AND observed_allocation_ids[1] = allocation_id"
)
# At least one observed allocation, and the booked one is among them.
_ALLOCATION_OBSERVED = (
    "cardinality(observed_allocation_ids) >= 1 "
    "AND allocation_id = ANY(observed_allocation_ids)"
)

_LEDGER_COLUMNS_0030 = ["user_id", "exchange", "venue", "exchange_fill_id"]
_LEDGER_COLUMNS_0049 = [*_LEDGER_COLUMNS_0030, "allocation_id"]


def upgrade() -> None:
    op.create_table(
        _SHARES,
        sa.Column("proposal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("allocation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exchange_fill_id", sa.Text(), nullable=False),
        sa.Column("strategy_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("quantity", sa.Numeric(38, 18), nullable=False),
        sa.Column("fee", sa.Numeric(38, 18), nullable=False),
        sa.PrimaryKeyConstraint(
            "proposal_id", "allocation_id", "exchange_fill_id", name=f"{_SHARES}_pkey"
        ),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            [f"{_PROPOSALS}.id"],
            name="fk_booking_proposal_shares_proposal",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["allocation_id"], ["reservations.id"], name="fk_booking_proposal_shares_allocation"
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"], ["strategies.id"], name="fk_booking_proposal_shares_strategy"
        ),
        sa.CheckConstraint("quantity > 0", name="ck_booking_proposal_shares_quantity_positive"),
        sa.CheckConstraint("fee >= 0", name="ck_booking_proposal_shares_fee_not_negative"),
    )

    op.drop_constraint(_OLD_CHECK, _PROPOSALS, type_="check")
    op.create_check_constraint(_NEW_CHECK, _PROPOSALS, _ALLOCATION_OBSERVED)

    op.drop_constraint(_LEDGER_UNIQUE, _LEDGER, type_="unique")
    op.create_unique_constraint(_LEDGER_UNIQUE, _LEDGER, _LEDGER_COLUMNS_0049)


def downgrade() -> None:
    bind = op.get_bind()
    shared = bind.execute(
        sa.text(
            f"SELECT id FROM {_PROPOSALS} "  # noqa: S608
            "WHERE cardinality(observed_allocation_ids) > 1 "
            f"OR EXISTS (SELECT 1 FROM {_SHARES} s WHERE s.proposal_id = {_PROPOSALS}.id) "
            "ORDER BY id"
        )
    ).fetchall()
    if shared:
        ids = ", ".join(str(row[0]) for row in shared)
        raise RuntimeError(
            f"{len(shared)} booking proposal(s) ({ids}) close several allocations at once -- a "
            "shared close, which the pre-0049 shape cannot represent: its single-allocation "
            "CHECK would refuse them, and dropping their shares would erase what they say "
            "they booked. Nothing was changed."
        )
    twice = bind.execute(
        sa.text(
            "SELECT exchange_fill_id FROM "  # noqa: S608
            f"{_LEDGER} GROUP BY user_id, exchange, venue, exchange_fill_id "
            "HAVING count(*) > 1 ORDER BY exchange_fill_id"
        )
    ).fetchall()
    if twice:
        fills = ", ".join(str(row[0]) for row in twice)
        raise RuntimeError(
            f"{len(twice)} venue fill id(s) ({fills}) are recorded under more than one "
            "allocation in ledger_entries -- one fill of a shared close booked per "
            "allocation, which the pre-0049 unique constraint would refuse. The ledger is "
            "append-only, so they cannot be removed. Nothing was changed."
        )

    op.drop_constraint(_LEDGER_UNIQUE, _LEDGER, type_="unique")
    op.create_unique_constraint(_LEDGER_UNIQUE, _LEDGER, _LEDGER_COLUMNS_0030)

    op.drop_constraint(_NEW_CHECK, _PROPOSALS, type_="check")
    op.create_check_constraint(_OLD_CHECK, _PROPOSALS, _SINGLE_ALLOCATION)

    op.drop_table(_SHARES)
