"""The ``needs_owner`` rule: which open CONFIRMED discrepancies wait on the
owner and which are on their way to being booked without them (design.md's
PR 15 addendum § D; owner decision 66 Q3 and Q9, 2026-10-16).

One pure function sorts every open CONFIRMED discrepancy into exactly one of
four groups (``USER_ONLY`` is manual-trading MT.2's); an ``OBSERVED`` or a
resolved row belongs to none. It reads the confirmation STATE, never the
presence of ``confirmed_at`` (which survives a demotion), and compares
observations by ``Decimal`` value.

No framework imports, no I/O, no clock: ``now`` and the grace are arguments.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from strategy_manager.reconciliation.domain.discrepancy import (
    DiscrepancyKind,
    DiscrepancyStatus,
    Observation,
)
from strategy_manager.shared.domain.errors import InvariantViolation

_NEVER_BOOKABLE: frozenset[DiscrepancyKind] = frozenset(
    {DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE, DiscrepancyKind.NO_MATCHING_ALLOCATION}
)


class AttentionGroup(StrEnum):
    NEEDS_OWNER = "NEEDS_OWNER"
    BOOKED = "BOOKED"
    BEING_BOOKED = "BEING_BOOKED"
    USER_ONLY = "USER_ONLY"


class NeedsOwnerReason(StrEnum):
    NOT_BOOKABLE = "NOT_BOOKABLE"
    SEVERAL_ALLOCATIONS = "SEVERAL_ALLOCATIONS"
    """No longer produced (manual-trading MT.3): kept so a client that still names it
    keeps reading. A close over several allocations is NOT_BOOKED like any other."""
    NOT_BOOKED = "NOT_BOOKED"
    REASON_UNKNOWN = "REASON_UNKNOWN"


@dataclass(frozen=True, slots=True)
class ConfirmedRow:
    """What the rule reads of one discrepancy row. ``status`` and ``resolved``
    come from the row; ``observation`` is its CURRENT kind and both nets;
    ``approved_observations`` are the observations frozen by every APPROVED
    proposal of that discrepancy."""

    status: DiscrepancyStatus
    resolved: bool
    observation: Observation
    open_allocation_count: int
    confirmed_at: datetime | None
    approved_observations: Sequence[Observation]
    touched: bool
    """Whether the row's user has ever had an execution attempt or a live fill
    of this system on the row's pool and market (manual-trading MT.2). It is
    read only for a ``NO_MATCHING_ALLOCATION``; every other kind ignores it."""


@dataclass(frozen=True, slots=True)
class Attention:
    group: AttentionGroup
    reason: NeedsOwnerReason | None = None


def is_user_only(row: ConfirmedRow) -> bool:
    """A CONFIRMED, unresolved ``NO_MATCHING_ALLOCATION`` on a market this
    system never touched for the row's user: a position its user opened by
    hand, which no operator can act on and so no operator surface lists
    (manual-trading S3)."""

    return (
        row.status == DiscrepancyStatus.CONFIRMED
        and not row.resolved
        and row.observation.kind is DiscrepancyKind.NO_MATCHING_ALLOCATION
        and not row.touched
    )


def sort_confirmed(row: ConfirmedRow, now: datetime, grace: timedelta) -> Attention | None:
    """The group (and, for NEEDS_OWNER, the reason) of ``row``, or ``None``
    when it is OBSERVED or resolved. Design § D, first match wins."""

    if row.status != DiscrepancyStatus.CONFIRMED or row.resolved:
        return None

    if is_user_only(row):
        return Attention(AttentionGroup.USER_ONLY)

    if row.observation.kind in _NEVER_BOOKABLE:
        return Attention(AttentionGroup.NEEDS_OWNER, NeedsOwnerReason.NOT_BOOKABLE)

    # ``Observation`` is a frozen dataclass: ``in`` compares kind and both
    # nets by value, so ``0.5`` and ``0.50`` are the same observation.
    if row.observation in row.approved_observations:
        return Attention(AttentionGroup.BOOKED)

    # Not a rule of its own since manual-trading MT.3: a close over several allocations
    # on one side is shared out and booked like a single allocation's, so it waits the
    # same grace. What keeps one from being booked (opposite sides, a fee in the base
    # coin) is a refusal the sweep makes with the nets it reads then, which the scan's
    # row, carrying only the total, cannot tell; it reaches the owner through the
    # NOT_BOOKED below, named by the refusal the worker remembers.
    if row.confirmed_at is None:
        raise InvariantViolation("a CONFIRMED discrepancy carries no confirmed_at")
    if now - row.confirmed_at > grace:
        return Attention(AttentionGroup.NEEDS_OWNER, NeedsOwnerReason.NOT_BOOKED)

    return Attention(AttentionGroup.BEING_BOOKED)
