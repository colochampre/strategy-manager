"""Manual-trading MT.4 (S5): which other strategy holds the side opposite to an opening."""

from uuid import UUID

from strategy_manager.allocation.domain.opposite_position import HeldSide, opposite_holder

OWN = UUID("00000000-0000-0000-0000-000000000001")
LOW = UUID("00000000-0000-0000-0000-00000000000a")
HIGH = UUID("00000000-0000-0000-0000-00000000000f")


def test_another_strategy_on_the_opposite_side_is_named_whichever_side_opens() -> None:
    assert opposite_holder(OWN, True, [HeldSide(LOW, long=False)]) == LOW
    assert opposite_holder(OWN, False, [HeldSide(LOW, long=True)]) == LOW


def test_the_same_side_and_the_opening_strategy_itself_are_never_named() -> None:
    assert opposite_holder(OWN, True, [HeldSide(LOW, long=True)]) is None
    assert opposite_holder(OWN, True, [HeldSide(OWN, long=False)]) is None
    assert opposite_holder(OWN, True, []) is None


def test_of_several_holders_the_lowest_id_is_named_whatever_the_order_read() -> None:
    holdings = [HeldSide(HIGH, long=False), HeldSide(LOW, long=False), HeldSide(OWN, long=False)]

    assert opposite_holder(OWN, True, holdings) == LOW
    assert opposite_holder(OWN, True, list(reversed(holdings))) == LOW
