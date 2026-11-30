"""Which other strategy, if any, holds the market an opening is on (manual-trading MT.4,
S5, and MT.6, S8).

On a one-way futures account the venue keeps ONE position per market.
- An opening on the side opposite to another strategy's position does not open anything
  there: it reduces or flips that position, while the ledger keeps both allocations open.
- An opening on the same side joins that position, and both venues' stops cover the whole
  of it (Bybit's ``tpslMode "Full"``, Binance's ``closePosition``). One strategy's stop
  would close the other's share, and the stop watcher could book neither.
So either is refused before any capital is reserved; when other strategies hold both
sides, the opposite side is the reason given. The opening strategy's own allocation is
never this rule's concern (a REVERSE whose close is still in flight, or ``HoldingGuard``'s
cases)."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

OPPOSITE_POSITION_HELD_SKIP_REASON = "OPPOSITE_POSITION_HELD"
SAME_SIDE_POSITION_HELD_SKIP_REASON = "SAME_SIDE_POSITION_HELD"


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

    return _lowest_other(strategy_id, holdings, long=not opens_long)


def same_side_holder(
    strategy_id: UUID, opens_long: bool, holdings: Iterable[HeldSide]
) -> UUID | None:
    """The other strategy holding the opening's own side, or ``None``; the lowest id
    when several do."""

    return _lowest_other(strategy_id, holdings, long=opens_long)


def _lowest_other(strategy_id: UUID, holdings: Iterable[HeldSide], *, long: bool) -> UUID | None:
    holders = sorted(
        {
            holding.strategy_id
            for holding in holdings
            if holding.strategy_id != strategy_id and holding.long is long
        },
        key=str,
    )
    return holders[0] if holders else None
