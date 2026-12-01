"""``ReadSkippedOpenings``: how the refused openings of a pool are grouped by cause
(skipped-openings SO.2, contract L6). The SQL that feeds it is proven on PostgreSQL in
``tests/signals/infrastructure/test_openings_router.py``."""

from collections.abc import Mapping
from uuid import UUID, uuid4

from strategy_manager.allocation.domain.pool_key import PoolKey
from strategy_manager.shared.domain.money import Currency, Exchange, Venue
from strategy_manager.signals.application.read_skipped_openings import (
    DecidedOpenings,
    OpeningCounts,
    ReadSkippedOpenings,
)

_POOL = PoolKey(Exchange.BYBIT, Venue.USDT_M, Currency.USDT)


class _Source:
    def __init__(self, processed: int, rejected: Mapping[str | None, int]) -> None:
        self._decided = DecidedOpenings(processed, rejected)

    async def decided(self, user_id: UUID, pool: PoolKey) -> DecidedOpenings:
        return self._decided


async def _read(processed: int, rejected: Mapping[str | None, int]) -> OpeningCounts:
    return await ReadSkippedOpenings(_Source(processed, rejected)).read(uuid4(), _POOL)


async def test_the_three_availability_reasons_count_as_capital() -> None:
    counts = await _read(
        0,
        {
            "NO_AVAILABILITY": 1,
            "INSUFFICIENT_AVAILABILITY": 2,
            "PARTIAL_BELOW_MIN_ORDER_SIZE": 4,
        },
    )

    assert counts == OpeningCounts(
        total=7, skipped=7, capital=7, below_minimum=0, overlap=0, other=0
    )


async def test_a_share_below_the_minimum_order_is_its_own_cause() -> None:
    """SO.4 (owner L7): the share is decided from the pool's total before availability
    is read, so it says nothing about other strategies using the capital."""
    counts = await _read(2, {"REQUEST_BELOW_MIN_ORDER_SIZE": 3, "NO_AVAILABILITY": 1})

    assert counts == OpeningCounts(
        total=6, skipped=4, capital=1, below_minimum=3, overlap=0, other=0
    )


async def test_the_two_holding_reasons_count_as_overlap() -> None:
    counts = await _read(0, {"SAME_SIDE_POSITION_HELD": 5, "OPPOSITE_POSITION_HELD": 6})

    assert counts == OpeningCounts(
        total=11, skipped=11, capital=0, below_minimum=0, overlap=11, other=0
    )


async def test_every_other_reason_and_a_missing_one_count_as_other() -> None:
    counts = await _read(0, {"STRATEGY_ARCHIVED": 2, "EXCHANGE_KEY_READ_ONLY": 1, None: 4})

    assert counts == OpeningCounts(
        total=7, skipped=7, capital=0, below_minimum=0, overlap=0, other=7
    )


async def test_the_processed_ones_add_to_the_total_and_not_to_the_skipped() -> None:
    counts = await _read(8, {"NO_AVAILABILITY": 1, "SAME_SIDE_POSITION_HELD": 2, "X": 3})

    assert counts == OpeningCounts(
        total=14, skipped=6, capital=1, below_minimum=0, overlap=2, other=3
    )


async def test_no_opening_at_all_is_all_zeros() -> None:
    assert await _read(0, {}) == OpeningCounts(0, 0, 0, 0, 0, 0)
