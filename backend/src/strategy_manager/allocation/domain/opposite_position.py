"""Which other strategy, if any, holds the side opposite to an opening (manual-trading
MT.4, S5).

On a one-way futures account the venue keeps ONE position per market. An opening on
the side opposite to another strategy's position does not open anything there: it
reduces or flips that position, while the ledger keeps both allocations open. So it
is refused before any capital is reserved. A position on the same side is not this
rule's concern, and neither is the opening strategy's own allocation (a REVERSE
whose close is still in flight)."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

OPPOSITE_POSITION_HELD_SKIP_REASON = "OPPOSITE_POSITION_HELD"


@dataclass(frozen=True, slots=True)
class HeldSide:
    """One strategy's LIVE position on a market, or its LIVE opening still in flight
    there, and the side it is on."""

    strategy_id: UUID
    long: bool


def opposite_holder(
    strategy_id: UUID, opens_long: bool, holdings: Iterable[HeldSide]
) -> UUID | None:
    """The other strategy holding the opposite side, or ``None``. When several do,
    the lowest id, so the answer does not depend on the order rows were read in."""

    holders = sorted(
        {
            holding.strategy_id
            for holding in holdings
            if holding.strategy_id != strategy_id and holding.long is not opens_long
        },
        key=str,
    )
    return holders[0] if holders else None
