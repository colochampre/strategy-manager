"""Manual-trading MT.5a (S6): while the system's own path for a flat futures venue is still
pending, the admin is not told. Pure: no DB, no I/O.

An ``ATTRIBUTABLE_FULL_CLOSE`` of a futures pool is NOT_BOOKED to the admin only once the
reconciled-close grace plus 15 minutes have passed: the system tried and did not manage. Every
other kind, and a full close on a spot pool, keeps the ordinary grace.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from strategy_manager.reconciliation.domain.attention import (
    RECONCILED_CLOSE_ATTENTION_MARGIN,
    AttentionGroup,
    ConfirmedRow,
    NeedsOwnerReason,
    sort_confirmed,
)
from strategy_manager.reconciliation.domain.discrepancy import (
    DiscrepancyKind,
    DiscrepancyStatus,
    Observation,
)
from strategy_manager.reconciliation.domain.reconciled_close import (
    closing_side,
    is_reconciled_close_candidate,
)

_NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
_GRACE = timedelta(seconds=300)
_RECONCILED_GRACE = timedelta(seconds=3600)
_FULL = DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE


def _row(
    kind: DiscrepancyKind, confirmed_ago: timedelta, *, venue: str = "usdt-m"
) -> ConfirmedRow:
    return ConfirmedRow(
        status=DiscrepancyStatus.CONFIRMED,
        resolved=False,
        observation=Observation(kind, Decimal("0"), Decimal("0.5")),
        open_allocation_count=1,
        confirmed_at=_NOW - confirmed_ago,
        approved_observations=(),
        fault_sign=True,
        reconciled_close_pending=is_reconciled_close_candidate(kind, venue),
    )


def _sort(row: ConfirmedRow) -> tuple[AttentionGroup, NeedsOwnerReason | None]:
    attention = sort_confirmed(row, _NOW, _GRACE, _RECONCILED_GRACE)
    assert attention is not None
    return attention.group, attention.reason


def test_the_margin_is_fifteen_minutes() -> None:
    assert RECONCILED_CLOSE_ATTENTION_MARGIN == timedelta(minutes=15)


def test_a_futures_full_close_past_the_ordinary_grace_is_still_being_booked() -> None:
    assert _sort(_row(_FULL, timedelta(minutes=45))) == (AttentionGroup.BEING_BOOKED, None)


def test_a_futures_full_close_waits_the_reconciled_grace_plus_the_margin() -> None:
    limit = _RECONCILED_GRACE + RECONCILED_CLOSE_ATTENTION_MARGIN

    assert _sort(_row(_FULL, limit)) == (AttentionGroup.BEING_BOOKED, None)
    assert _sort(_row(_FULL, limit + timedelta(seconds=1))) == (
        AttentionGroup.NEEDS_OWNER,
        NeedsOwnerReason.NOT_BOOKED,
    )


def test_a_full_close_of_a_spot_pool_keeps_the_ordinary_grace() -> None:
    assert _sort(_row(_FULL, timedelta(seconds=301), venue="spot")) == (
        AttentionGroup.NEEDS_OWNER,
        NeedsOwnerReason.NOT_BOOKED,
    )


@pytest.mark.parametrize(
    "kind",
    [
        DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION,
        DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE,
        DiscrepancyKind.NO_MATCHING_ALLOCATION,
    ],
)
def test_every_other_kind_is_routed_as_before_on_a_futures_pool(kind: DiscrepancyKind) -> None:
    expected = (
        NeedsOwnerReason.NOT_BOOKED
        if kind is DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION
        else NeedsOwnerReason.NOT_BOOKABLE
    )

    assert _sort(_row(kind, timedelta(seconds=301))) == (AttentionGroup.NEEDS_OWNER, expected)


def test_a_single_allocation_inside_the_ordinary_grace_is_being_booked() -> None:
    kind = DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION
    assert _sort(_row(kind, timedelta(seconds=299))) == (AttentionGroup.BEING_BOOKED, None)


def test_without_a_reconciled_grace_the_rule_is_off_and_the_old_routing_stands() -> None:
    row = _row(_FULL, timedelta(minutes=45))

    attention = sort_confirmed(row, _NOW, _GRACE)

    assert attention is not None
    assert (attention.group, attention.reason) == (
        AttentionGroup.NEEDS_OWNER,
        NeedsOwnerReason.NOT_BOOKED,
    )


@pytest.mark.parametrize(
    ("kind", "venue", "expected"),
    [
        (_FULL, "usdt-m", True),
        (_FULL, "spot", False),
        (_FULL, "coin-m", False),
        (DiscrepancyKind.ATTRIBUTABLE_SINGLE_ALLOCATION, "usdt-m", False),
        (DiscrepancyKind.AMBIGUOUS_PARTIAL_REDUCE, "usdt-m", False),
        (DiscrepancyKind.NO_MATCHING_ALLOCATION, "usdt-m", False),
    ],
)
def test_only_a_futures_full_close_is_a_candidate(
    kind: DiscrepancyKind, venue: str, expected: bool
) -> None:
    assert is_reconciled_close_candidate(kind, venue) is expected


def test_a_long_is_closed_by_selling_and_a_short_by_buying() -> None:
    assert closing_side(Decimal("0.5")) == "SELL"
    assert closing_side(Decimal("-0.5")) == "BUY"
    with pytest.raises(ValueError, match="flat"):
        closing_side(Decimal("0"))
