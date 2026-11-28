"""What makes the shares of a shared close consistent with the proposal that holds
them (manual-trading MT.3, S4).

A CHECK cannot see another table, so the schema lets a proposal observe several
allocations without saying how its fills were shared. This is the rule, asserted
where a proposal is written and again where it is approved: money moves on these
rows, and a proposal read back from storage is not trusted to be what was written.
"""

from collections.abc import Sequence
from decimal import Decimal, localcontext
from uuid import UUID

from strategy_manager.reconciliation.application.ports import (
    ProposalShare,
    ProposedFillSnapshot,
)

_ZERO = Decimal("0")


def shares_problem(
    observed_allocation_ids: Sequence[UUID],
    fills: Sequence[ProposedFillSnapshot],
    shares: Sequence[ProposalShare],
) -> str | None:
    """Why ``shares`` are not a consistent sharing of ``fills`` over the allocations
    of a shared proposal, or ``None`` when they are.

    Consistent means: two or more observed allocations; the shares name exactly
    those allocations, each at least once; every share names one of the frozen
    fills, once per allocation, with a positive quantity and a fee not below zero;
    and, per fill, the quantities add up to the fill's quantity and the fees to its
    fee, exactly.
    """

    observed = set(observed_allocation_ids)
    if len(observed) < 2 or len(observed) != len(observed_allocation_ids):
        return "a shared proposal observes at least two distinct allocations"
    if not shares:
        return "a shared proposal carries its shares"
    named = {share.allocation_id for share in shares}
    if named != observed:
        return "the shares do not name exactly the observed allocations"
    by_fill = {fill.exchange_fill_id: fill for fill in fills}
    if len(by_fill) != len(fills):
        return "the frozen fills repeat a fill id"
    keys = [(share.allocation_id, share.exchange_fill_id) for share in shares]
    if len(set(keys)) != len(keys):
        return "a fill is shared to the same allocation more than once"
    for share in shares:
        if share.exchange_fill_id not in by_fill:
            return f"a share names fill {share.exchange_fill_id!r}, which was not frozen"
        if share.quantity <= _ZERO or share.fee < _ZERO:
            return "a share has no positive quantity or a negative fee"
    # Exact sums: Decimal's default context keeps 28 digits, fewer than a sum of
    # 18-decimal quantities can need.
    with localcontext() as context:
        context.prec = 80
        for fill in fills:
            of_fill = [s for s in shares if s.exchange_fill_id == fill.exchange_fill_id]
            if not of_fill:
                return f"fill {fill.exchange_fill_id!r} is not shared to any allocation"
            if sum((s.quantity for s in of_fill), _ZERO) != fill.quantity:
                return f"the shares of fill {fill.exchange_fill_id!r} do not add up to it"
            if sum((s.fee for s in of_fill), _ZERO) != fill.fee:
                return f"the fees of fill {fill.exchange_fill_id!r} do not add up to its fee"
    return None
