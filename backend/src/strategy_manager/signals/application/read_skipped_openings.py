"""The openings a user's subscriptions did not make, in one pool (skipped-openings SO.2,
owner approval L6).

An opening is a delivery that runs the opening half of its signal
(``signal_deliveries.opens``). It is *decided* once it is PROCESSED or REJECTED; the
ones still in flight are left out. ``total`` is every decided opening and ``skipped``
the REJECTED ones, split by cause:

* capital: the pool had too little available, or what it could grant fell below the
  minimum order;
* below_minimum: the subscription's share of the pool's total asks for less than the
  minimum order (SO.4, owner L7). It is decided before availability is read, so it says
  nothing about other strategies using the capital;
* overlap: another of the user's strategies already holds the market;
* other: every other refusal (a suspension, an archived strategy, a key, a leverage
  cap...), and a refusal with no recorded reason.

Simulation and live are counted together: a refused delivery records no mode.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from strategy_manager.allocation.domain.decision import SkipReason
from strategy_manager.allocation.domain.opposite_position import (
    OPPOSITE_POSITION_HELD_SKIP_REASON,
    SAME_SIDE_POSITION_HELD_SKIP_REASON,
)
from strategy_manager.allocation.domain.pool_key import PoolKey

BELOW_MINIMUM_REASON: str = SkipReason.REQUEST_BELOW_MIN_ORDER_SIZE.value
CAPITAL_REASONS: frozenset[str] = frozenset(
    reason.value for reason in SkipReason if reason.value != BELOW_MINIMUM_REASON
)
OVERLAP_REASONS: frozenset[str] = frozenset(
    {SAME_SIDE_POSITION_HELD_SKIP_REASON, OPPOSITE_POSITION_HELD_SKIP_REASON}
)


@dataclass(frozen=True, slots=True)
class DecidedOpenings:
    """``processed`` is the PROCESSED openings; ``rejected_by_reason`` counts the
    REJECTED ones by ``outcome_reason`` (``None`` for a refusal that recorded none)."""

    processed: int
    rejected_by_reason: Mapping[str | None, int]


@dataclass(frozen=True, slots=True)
class OpeningCounts:
    total: int
    skipped: int
    capital: int
    below_minimum: int
    overlap: int
    other: int


class DecidedOpeningsPort(Protocol):
    async def decided(self, user_id: UUID, pool: PoolKey) -> DecidedOpenings:
        """The user's decided openings in the pool, over the whole history."""
        ...


class ReadSkippedOpenings:
    def __init__(self, source: DecidedOpeningsPort) -> None:
        self._source = source

    async def read(self, user_id: UUID, pool: PoolKey) -> OpeningCounts:
        decided = await self._source.decided(user_id, pool)
        capital = below_minimum = overlap = other = 0
        for reason, count in decided.rejected_by_reason.items():
            if reason == BELOW_MINIMUM_REASON:
                below_minimum += count
            elif reason in CAPITAL_REASONS:
                capital += count
            elif reason in OVERLAP_REASONS:
                overlap += count
            else:
                other += count
        skipped = capital + below_minimum + overlap + other
        return OpeningCounts(
            total=decided.processed + skipped,
            skipped=skipped,
            capital=capital,
            below_minimum=below_minimum,
            overlap=overlap,
            other=other,
        )
