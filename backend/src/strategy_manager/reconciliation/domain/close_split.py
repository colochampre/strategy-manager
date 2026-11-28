"""The split of a full close shared by several allocations (manual-trading MT.3, S4).

A flat venue under several open allocations is one close, but the ledger books a
close per allocation: each allocation takes ITS OWN net, never more or less, and
each venue fill is shared out over the allocations so that nothing is invented or
lost. Two sums are exact, to the last digit the ledger holds (``1e-18``):

* per allocation, its shares over all the fills add up to its net;
* per fill, its shares over all the allocations add up to the fill's quantity.

Shares are proportional to the nets, rounded DOWN to ``1e-18``. The rounding is
settled in a fixed order so the answer never depends on the order the inputs came
in: fills by ``(filled_at, id)`` (``canonical_order``), allocations by id. The LAST
fill takes each allocation's remainder, the LAST allocation takes each fill's
remainder, and the corner takes what is left of both. The fee of a fill is shared by
the same proportion, the last allocation that has a share of that fill taking its
remainder. The price stays the fill's: every allocation closes at the same price.

The arithmetic is integers of ``1e-18``: ``Decimal``'s default context rounds a
product at 28 digits, which a ledger quantity times a ledger quantity exceeds.

No framework imports, no I/O, no clock.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from strategy_manager.reconciliation.domain.booking import ProposedFill, canonical_order
from strategy_manager.shared.domain.errors import InvariantViolation

_ZERO = Decimal("0")
_DECIMALS = 18


class SplitRefusalReason(StrEnum):
    """Mirrors the ``BookingRefusal`` values of the same name, so a caller maps by
    value, as it does for ``MatchRefusalReason``."""

    OPPOSITE_SIDES = "OPPOSITE_SIDES"
    BASE_FEE_SHARED = "BASE_FEE_SHARED"
    SPLIT_REFUSED = "SPLIT_REFUSED"


@dataclass(frozen=True, slots=True)
class AllocationNet:
    """One open allocation of the market and its own signed net base: long
    positive, short negative, fee-adjusted as the ledger reads it."""

    allocation_id: UUID
    net_base: Decimal


@dataclass(frozen=True, slots=True)
class CloseShare:
    """The part of one venue fill that closes one allocation. Always a positive
    quantity; a share of zero is never produced."""

    allocation_id: UUID
    exchange_fill_id: str
    quantity: Decimal
    fee: Decimal


@dataclass(frozen=True, slots=True)
class SplitRefused:
    """A typed refusal, never an exception, like ``MatchRefused``."""

    reason: SplitRefusalReason
    detail: str


def _units(value: Decimal) -> int | None:
    """``value`` in whole units of ``1e-18``, or ``None`` when it is not a whole
    number of them (a finer quantity than the ledger holds)."""

    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return None
    magnitude = int("".join(map(str, digits)) or "0")
    shift = exponent + _DECIMALS
    if shift >= 0:
        units = magnitude * int("1" + "0" * shift)
    else:
        divisor = int("1" + "0" * -shift)
        if magnitude % divisor:
            return None
        units = magnitude // divisor
    return -units if sign else units


def _decimal(units: int) -> Decimal:
    # Built from text: exact whatever the context's precision.
    return Decimal(f"{units}E-{_DECIMALS}")


def _refused(reason: SplitRefusalReason, detail: str) -> SplitRefused:
    return SplitRefused(reason, detail)


def split_close(
    fills: Sequence[ProposedFill], nets: Sequence[AllocationNet], settlement_currency: str
) -> tuple[CloseShare, ...] | SplitRefused:
    """Shares the closing ``fills`` out over the allocations in ``nets``.

    ``fills`` are the matched fills of the close, ``nets`` the allocations open on
    the market with their own nets. Refuses, never raises, when the close cannot be
    shared exactly: the allocations are not all on one side (``OPPOSITE_SIDES``); a
    fill's fee is not in ``settlement_currency``, which would change each net by a
    share of it (``BASE_FEE_SHARED``); or anything else that stops the two sums
    being exact -- the fills are not on the closing side, do not add up to the nets,
    carry a finer quantity or fee than the ledger holds, a negative fee, or the
    rounding would leave a negative share (``SPLIT_REFUSED``).
    """

    if not nets or not fills:
        return _refused(SplitRefusalReason.SPLIT_REFUSED, "no allocation or no fill to split")

    ordered_nets = sorted(nets, key=lambda net: net.allocation_id)
    sides = {net.net_base > _ZERO for net in ordered_nets}
    if len(sides) > 1 or any(net.net_base == _ZERO for net in ordered_nets):
        return _refused(
            SplitRefusalReason.OPPOSITE_SIDES,
            "the open allocations are not all on the same side",
        )
    long_position = ordered_nets[0].net_base > _ZERO

    ordered_fills = canonical_order(fills)
    settlement = settlement_currency.upper()
    base_fee = sorted(
        {fill.exchange_fill_id for fill in ordered_fills if fill.fee_currency.upper() != settlement}
    )
    if base_fee:
        return _refused(
            SplitRefusalReason.BASE_FEE_SHARED,
            f"fill(s) {base_fee} charge a fee outside {settlement_currency}",
        )

    closing_side = "SELL" if long_position else "BUY"
    wrong_side = sorted(
        {fill.exchange_fill_id for fill in ordered_fills if fill.side != closing_side}
    )
    if wrong_side:
        return _refused(
            SplitRefusalReason.SPLIT_REFUSED,
            f"fill(s) {wrong_side} are not on the closing side {closing_side}",
        )

    net_units: list[int] = []
    for net in ordered_nets:
        units = _units(abs(net.net_base))
        if units is None:
            return _refused(
                SplitRefusalReason.SPLIT_REFUSED,
                f"net of allocation {net.allocation_id} is finer than the ledger holds",
            )
        net_units.append(units)
    quantity_units: list[int] = []
    fee_units: list[int] = []
    for fill in ordered_fills:
        quantity = _units(fill.quantity)
        fee = _units(fill.fee)
        if quantity is None or fee is None:
            return _refused(
                SplitRefusalReason.SPLIT_REFUSED,
                f"fill {fill.exchange_fill_id!r} is finer than the ledger holds",
            )
        if quantity <= 0 or fee < 0:
            return _refused(
                SplitRefusalReason.SPLIT_REFUSED,
                f"fill {fill.exchange_fill_id!r} has no positive quantity or a negative fee",
            )
        quantity_units.append(quantity)
        fee_units.append(fee)

    total = sum(quantity_units)
    if total != sum(net_units):
        return _refused(
            SplitRefusalReason.SPLIT_REFUSED,
            "the fills do not add up to the open allocations' nets",
        )

    rows = len(ordered_nets)
    columns = len(ordered_fills)
    matrix = [[0] * columns for _ in range(rows)]
    for row in range(rows - 1):
        for column in range(columns - 1):
            matrix[row][column] = net_units[row] * quantity_units[column] // total
        matrix[row][columns - 1] = net_units[row] - sum(matrix[row][: columns - 1])
    for column in range(columns - 1):
        matrix[rows - 1][column] = quantity_units[column] - sum(
            matrix[row][column] for row in range(rows - 1)
        )
    matrix[rows - 1][columns - 1] = quantity_units[columns - 1] - sum(
        matrix[row][columns - 1] for row in range(rows - 1)
    )

    if any(cell < 0 for line in matrix for cell in line):
        return _refused(
            SplitRefusalReason.SPLIT_REFUSED,
            "sharing the close exactly would leave an allocation a negative share",
        )
    # Mathematically guaranteed; a failure here is a bug, never a market condition.
    for row in range(rows):
        if sum(matrix[row]) != net_units[row]:
            raise InvariantViolation("a split allocation's shares do not add up to its net")
    for column in range(columns):
        if sum(matrix[row][column] for row in range(rows)) != quantity_units[column]:
            raise InvariantViolation("a split fill's shares do not add up to the fill")

    shares: list[CloseShare] = []
    fee_of: dict[tuple[int, int], int] = {}
    for column in range(columns):
        holders = [row for row in range(rows) if matrix[row][column] > 0]
        given = 0
        for row in holders[:-1]:
            share_of_fee = fee_units[column] * matrix[row][column] // quantity_units[column]
            fee_of[(row, column)] = share_of_fee
            given += share_of_fee
        fee_of[(holders[-1], column)] = fee_units[column] - given
    for row, net in enumerate(ordered_nets):
        for column, fill in enumerate(ordered_fills):
            if matrix[row][column] > 0:
                shares.append(
                    CloseShare(
                        allocation_id=net.allocation_id,
                        exchange_fill_id=fill.exchange_fill_id,
                        quantity=_decimal(matrix[row][column]),
                        fee=_decimal(fee_of[(row, column)]),
                    )
                )
    return tuple(shares)
