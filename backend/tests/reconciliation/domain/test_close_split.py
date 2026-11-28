"""Unit tests for the pure split of a shared full close (manual-trading MT.3, S4).

A flat venue closed several allocations at once; each takes its own net, and each
fill is shared out over the allocations. The two exact sums are the point: per
allocation the shares add up to its net, per fill they add up to the fill. No
DB, no I/O.
"""

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from uuid import UUID

import pytest

from strategy_manager.reconciliation.domain.booking import ProposedFill
from strategy_manager.reconciliation.domain.close_split import (
    AllocationNet,
    CloseShare,
    SplitRefusalReason,
    SplitRefused,
    split_close,
)

_AT = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
_A1 = UUID("00000000-0000-0000-0000-000000000001")
_A2 = UUID("00000000-0000-0000-0000-000000000002")
_A3 = UUID("00000000-0000-0000-0000-000000000003")
_UNIT = Decimal("1E-18")


def _fill(
    fill_id: str,
    quantity: str,
    *,
    side: str = "SELL",
    fee: str = "0",
    fee_currency: str = "USDT",
    price: str = "2.6",
    at: datetime = _AT,
) -> ProposedFill:
    return ProposedFill(
        exchange_fill_id=fill_id,
        exchange_order_id=f"O-{fill_id}",
        side=side,
        quantity=Decimal(quantity),
        price=Decimal(price),
        fee=Decimal(fee),
        fee_currency=fee_currency,
        filled_at=at,
    )


def _shares(result: tuple[CloseShare, ...] | SplitRefused) -> tuple[CloseShare, ...]:
    assert not isinstance(result, SplitRefused), result
    return result


def _by_allocation(shares: tuple[CloseShare, ...]) -> dict[UUID, Decimal]:
    # The test's own sums are exact: Decimal's default context keeps 28 digits.
    with localcontext() as context:
        context.prec = 100
        totals: dict[UUID, Decimal] = {}
        for share in shares:
            totals[share.allocation_id] = (
                totals.get(share.allocation_id, Decimal(0)) + share.quantity
            )
        return totals


def _by_fill(shares: tuple[CloseShare, ...]) -> dict[str, Decimal]:
    with localcontext() as context:
        context.prec = 100
        totals: dict[str, Decimal] = {}
        for share in shares:
            totals[share.exchange_fill_id] = (
                totals.get(share.exchange_fill_id, Decimal(0)) + share.quantity
            )
        return totals


def test_one_fill_is_shared_out_in_proportion_to_the_nets() -> None:
    shares = _shares(
        split_close(
            [_fill("F1", "3")],
            [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2"))],
            "USDT",
        )
    )

    assert [(s.allocation_id, s.exchange_fill_id, s.quantity) for s in shares] == [
        (_A1, "F1", Decimal("1")),
        (_A2, "F1", Decimal("2")),
    ]


def test_each_allocation_takes_exactly_its_net_and_each_fill_exactly_its_quantity() -> None:
    fills = [_fill("F1", "0.4"), _fill("F2", "0.35", at=_AT + timedelta(seconds=1))]
    nets = [AllocationNet(_A1, Decimal("0.25")), AllocationNet(_A2, Decimal("0.5"))]

    shares = _shares(split_close(fills, nets, "USDT"))

    assert _by_allocation(shares) == {_A1: Decimal("0.25"), _A2: Decimal("0.5")}
    assert _by_fill(shares) == {"F1": Decimal("0.4"), "F2": Decimal("0.35")}


def test_shares_that_do_not_divide_evenly_still_add_up_exactly() -> None:
    """1/3 does not fit 18 decimals: the rounding goes to the last allocation and
    the last fill, never lost."""
    fills = [_fill("F1", "1"), _fill("F2", "2", at=_AT + timedelta(seconds=1))]
    nets = [
        AllocationNet(_A1, Decimal("1")),
        AllocationNet(_A2, Decimal("1")),
        AllocationNet(_A3, Decimal("1")),
    ]

    shares = _shares(split_close(fills, nets, "USDT"))

    assert _by_allocation(shares) == {_A1: Decimal(1), _A2: Decimal(1), _A3: Decimal(1)}
    assert _by_fill(shares) == {"F1": Decimal(1), "F2": Decimal(2)}
    first = next(s for s in shares if s.allocation_id == _A1 and s.exchange_fill_id == "F1")
    assert first.quantity == Decimal("0.333333333333333333")


def test_the_last_allocation_takes_each_fills_remainder() -> None:
    shares = _shares(
        split_close(
            [_fill("F1", "1"), _fill("F2", "2", at=_AT + timedelta(seconds=1))],
            [
                AllocationNet(_A1, Decimal("1")),
                AllocationNet(_A2, Decimal("1")),
                AllocationNet(_A3, Decimal("1")),
            ],
            "USDT",
        )
    )

    by_alloc = {s.allocation_id: s.quantity for s in shares if s.exchange_fill_id == "F1"}
    assert by_alloc[_A1] == by_alloc[_A2] == Decimal("0.333333333333333333")
    assert by_alloc[_A3] == Decimal("0.333333333333333334")


def test_the_order_of_the_inputs_does_not_change_the_answer() -> None:
    fills = [_fill("F1", "0.7"), _fill("F2", "0.3", at=_AT + timedelta(seconds=1))]
    nets = [
        AllocationNet(_A1, Decimal("0.3")),
        AllocationNet(_A2, Decimal("0.3")),
        AllocationNet(_A3, Decimal("0.4")),
    ]

    forward = split_close(fills, nets, "USDT")
    backward = split_close(list(reversed(fills)), list(reversed(nets)), "USDT")

    assert forward == backward


def test_a_zero_share_is_not_written() -> None:
    """A fill so small against a net that its share rounds to nothing leaves no
    row: a ledger row of quantity zero is refused by the table."""
    fills = [_fill("F1", "0.000000000000000001"), _fill("F2", "1", at=_AT + timedelta(seconds=1))]
    nets = [AllocationNet(_A1, Decimal("0.5")), AllocationNet(_A2, Decimal("0.500000000000000001"))]

    shares = _shares(split_close(fills, nets, "USDT"))

    assert all(s.quantity > 0 for s in shares)
    assert _by_allocation(shares) == {_A1: Decimal("0.5"), _A2: Decimal("0.500000000000000001")}
    assert _by_fill(shares) == {"F1": _UNIT, "F2": Decimal("1")}


def test_the_fee_follows_the_same_proportion_of_its_fill() -> None:
    shares = _shares(
        split_close(
            [_fill("F1", "3", fee="0.9")],
            [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2"))],
            "USDT",
        )
    )

    assert [(s.allocation_id, s.fee) for s in shares] == [
        (_A1, Decimal("0.3")),
        (_A2, Decimal("0.6")),
    ]


def test_a_fee_that_does_not_divide_evenly_adds_up_exactly_per_fill() -> None:
    fills = [
        _fill("F1", "1", fee="0.1"),
        _fill("F2", "2", fee="0.2", at=_AT + timedelta(seconds=1)),
    ]
    nets = [
        AllocationNet(_A1, Decimal("1")),
        AllocationNet(_A2, Decimal("1")),
        AllocationNet(_A3, Decimal("1")),
    ]

    shares = _shares(split_close(fills, nets, "USDT"))

    for fill_id, fee in (("F1", Decimal("0.1")), ("F2", Decimal("0.2"))):
        assert sum((s.fee for s in shares if s.exchange_fill_id == fill_id), Decimal(0)) == fee
    assert all(s.fee >= 0 for s in shares)


def test_the_price_stays_the_fills_so_a_share_carries_none_of_its_own() -> None:
    """A share is a quantity and a fee; the booking takes the price from the fill."""
    share = _shares(
        split_close(
            [_fill("F1", "2")],
            [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("1"))],
            "USDT",
        )
    )[0]

    assert set(CloseShare.__slots__) == {"allocation_id", "exchange_fill_id", "quantity", "fee"}
    assert share.exchange_fill_id == "F1"


def test_short_allocations_are_closed_by_buys() -> None:
    shares = _shares(
        split_close(
            [_fill("F1", "3", side="BUY")],
            [AllocationNet(_A1, Decimal("-1")), AllocationNet(_A2, Decimal("-2"))],
            "USDT",
        )
    )

    assert _by_allocation(shares) == {_A1: Decimal("1"), _A2: Decimal("2")}


def test_allocations_on_opposite_sides_are_refused() -> None:
    result = split_close(
        [_fill("F1", "1")],
        [AllocationNet(_A1, Decimal("2")), AllocationNet(_A2, Decimal("-1"))],
        "USDT",
    )

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.OPPOSITE_SIDES


def test_a_fee_in_the_base_coin_is_refused() -> None:
    result = split_close(
        [_fill("F1", "3", fee="0.001", fee_currency="STX")],
        [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2"))],
        "USDT",
    )

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.BASE_FEE_SHARED


def test_the_settlement_currency_is_compared_without_regard_to_case() -> None:
    result = split_close(
        [_fill("F1", "3", fee="0.1", fee_currency="usdt")],
        [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2"))],
        "USDT",
    )

    assert not isinstance(result, SplitRefused)


def test_fills_on_the_side_of_the_position_are_refused() -> None:
    result = split_close(
        [_fill("F1", "3", side="BUY")],
        [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2"))],
        "USDT",
    )

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.SPLIT_REFUSED


def test_fills_that_do_not_add_up_to_the_nets_are_refused() -> None:
    """The ledger moved after the scan: the nets read now are not what the fills closed."""
    result = split_close(
        [_fill("F1", "3")],
        [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("1.5"))],
        "USDT",
    )

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.SPLIT_REFUSED


def test_a_quantity_finer_than_the_ledgers_precision_is_refused() -> None:
    result = split_close(
        [_fill("F1", "3.0000000000000000001")],
        [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2.0000000000000000001"))],
        "USDT",
    )

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.SPLIT_REFUSED


def test_a_negative_fee_is_refused() -> None:
    result = split_close(
        [_fill("F1", "3", fee="-0.1")],
        [AllocationNet(_A1, Decimal("1")), AllocationNet(_A2, Decimal("2"))],
        "USDT",
    )

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.SPLIT_REFUSED


def test_a_share_that_would_be_negative_is_refused_and_never_returned() -> None:
    """At the last digit of the ledger's precision, the rounding the other allocations
    leave behind can exceed what the last allocation was owed of the last fill: nets and
    fills of 4, 5 and 1 units. The others round down to 1 and 2 units on the first two
    fills and take 1 and 1 on the last, so the last allocation would be left with minus one."""
    unit = Decimal("1E-18")
    fills = [
        _fill("F1", str(unit * 4), at=_AT),
        _fill("F2", str(unit * 5), at=_AT + timedelta(seconds=1)),
        _fill("F3", str(unit * 1), at=_AT + timedelta(seconds=2)),
    ]
    nets = [
        AllocationNet(_A1, unit * 4),
        AllocationNet(_A2, unit * 5),
        AllocationNet(_A3, unit * 1),
    ]

    result = split_close(fills, nets, "USDT")

    assert isinstance(result, SplitRefused)
    assert result.reason is SplitRefusalReason.SPLIT_REFUSED


@pytest.mark.parametrize("seed", range(60))
def test_random_nets_and_fills_always_add_up_exactly_both_ways(seed: int) -> None:
    rng = random.Random(seed)
    allocations = rng.randint(2, 5)
    fill_count = rng.randint(1, 6)
    nets = [
        AllocationNet(
            UUID(int=index + 1),
            Decimal(rng.randint(1, 10**rng.randint(3, 17))).scaleb(-rng.randint(0, 9)),
        )
        for index in range(allocations)
    ]
    with localcontext() as context:
        context.prec = 100
        total_units = int(sum((n.net_base.scaleb(18) for n in nets), Decimal(0)))
    # Cut the total into fill_count positive parts at random.
    cuts: set[int] = set()
    while len(cuts) < fill_count - 1:
        cuts.add(rng.randint(1, total_units - 1))
    bounds = [0, *sorted(cuts), total_units]
    fills = [
        _fill(
            f"F{index:02d}",
            str(Decimal(f"{bounds[index + 1] - bounds[index]}E-18")),
            fee=str(Decimal(rng.randint(0, 10**6)).scaleb(-rng.randint(0, 8))),
            at=_AT + timedelta(seconds=index),
        )
        for index in range(fill_count)
    ]

    result = split_close(fills, nets, "USDT")

    # Every net here is at least a billion units, far from the last digit where
    # the rounding could ever leave a negative share, so nothing may refuse.
    assert not isinstance(result, SplitRefused), result
    assert _by_allocation(result) == {n.allocation_id: n.net_base for n in nets}
    assert _by_fill(result) == {f.exchange_fill_id: f.quantity for f in fills}
    for fill in fills:
        assert sum(
            (s.fee for s in result if s.exchange_fill_id == fill.exchange_fill_id), Decimal(0)
        ) == fill.fee
    assert all(s.quantity > 0 and s.fee >= 0 for s in result)
    assert len({(s.allocation_id, s.exchange_fill_id) for s in result}) == len(result)
