"""The pure rules of a reconciled close (manual-trading MT.5a, S6): which discrepancy the
system closes by itself, and on which side.

A CONFIRMED ``ATTRIBUTABLE_FULL_CLOSE`` of a FUTURES pool whose flat venue no real fill could
book is closed in the ledger by the system, at an estimated price. Spot pools behave as they
always did. No framework imports, no I/O, no clock.
"""

from decimal import Decimal

from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyKind

RECONCILED_CLOSE_VENUES: frozenset[str] = frozenset({"usdt-m"})
"""The venues whose pool a reconciled close may touch. USDⓈ-M only: the owner's L12 contract
names futures, and Binance and Bybit are the exchanges that serve it."""


def is_reconciled_close_candidate(kind: DiscrepancyKind, venue: str) -> bool:
    """Whether a discrepancy of this ``kind`` on this ``venue`` is one the system closes by
    itself once the grace has passed."""
    return kind is DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE and venue in RECONCILED_CLOSE_VENUES


def closing_side(net_base: Decimal) -> str:
    """The side that closes an allocation holding ``net_base``: a SELL closes a long
    (positive net), a BUY a short (negative). A flat allocation has nothing to close."""
    if net_base > 0:
        return "SELL"
    if net_base < 0:
        return "BUY"
    raise ValueError("a flat allocation has no closing side")
