"""Manual-trading MT.4 (S5) and MT.6 (S8): an opening beside another strategy's open
position on the same pair is refused inside the pool lock.

On a one-way futures account the venue holds one position per market. An opening on the
opposite side would reduce or flip the other strategy's position while the ledger kept
both open (``OPPOSITE_POSITION_HELD``). One on the same side would share that position,
and both venues' stops cover the whole of it (``SAME_SIDE_POSITION_HELD``). Either is
refused before any capital is reserved.

The real-PostgreSQL proofs (every spelling, the in-flight reservation, the lock) live
in ``tests/allocation/infrastructure/test_market_holdings_integration.py``.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from strategy_manager.allocation.application.allocate_capital import (
    AllocateCapital,
    AllocateCommand,
)
from strategy_manager.allocation.application.ports import PoolBalance
from strategy_manager.allocation.domain.decision import DecisionOutcome
from strategy_manager.allocation.domain.lock_key import LockKey
from strategy_manager.allocation.domain.opposite_position import HeldSide
from strategy_manager.shared.domain.mode import Mode
from strategy_manager.shared.domain.money import Currency, Money
from tests.allocation.application.test_allocate_capital import (
    FakePoolBalancePort,
    FakeReservationRepository,
    FakeStrategyPolicyPort,
    FrozenClock,
    _enabled_snapshot,
)
from tests.allocation.fakes import (
    ActiveSubscription,
    AnyKeyTrades,
    FixedUserMode,
    RecordingPoolStatus,
    RecordingSkipRecorder,
    ScriptedMarketHoldings,
)
from tests.owner import OWNER_ID

OTHER_STRATEGY = UUID("00000000-0000-0000-0000-00000000000b")


class _EventLock:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def acquire(self, key: LockKey) -> None:
        self._events.append("lock")


class _EventCommit:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def commit(self) -> None:
        self._events.append("commit")


@dataclass
class _Rig:
    use_case: AllocateCapital
    strategy_id: UUID
    holdings: ScriptedMarketHoldings
    reservations: FakeReservationRepository
    recorder: RecordingSkipRecorder
    events: list[str]

    def command(
        self, signal_id: UUID, delivery_id: UUID, mode: Mode = Mode.LIVE
    ) -> AllocateCommand:
        return AllocateCommand(
            signal_id=signal_id,
            strategy_id=self.strategy_id,
            requested=Money(amount=Decimal("200"), currency=Currency.USDT),
            user_id=OWNER_ID,
            delivery_id=delivery_id,
            pre_checked_mode=mode,
        )


def _rig(
    *, opens_long: bool, holdings: tuple[HeldSide, ...], mode: Mode = Mode.LIVE
) -> _Rig:
    events: list[str] = []
    strategy_id = uuid4()
    market = ScriptedMarketHoldings(
        symbol="STXUSDT.P", long=opens_long, holdings=holdings, events=events
    )
    reservations = FakeReservationRepository()
    recorder = RecordingSkipRecorder()
    use_case = AllocateCapital(
        strategy_policy=FakeStrategyPolicyPort(_enabled_snapshot(strategy_id=strategy_id)),
        pool_balance=FakePoolBalancePort(
            PoolBalance(
                total=Decimal("1000"), available=Decimal("1000"), min_order_size=Decimal("10")
            )
        ),
        lock=_EventLock(events),
        reservations=reservations,
        commit=_EventCommit(events),
        clock=FrozenClock(datetime(2026, 1, 1, tzinfo=UTC)),
        reservation_ttl_seconds=30,
        skip_recorder=recorder,
        pool_status=RecordingPoolStatus(disabled=False),
        user_mode=FixedUserMode(mode=mode),
        trade_capability=AnyKeyTrades(),
        subscription_state=ActiveSubscription(),
        market_holdings=market,
    )
    return _Rig(use_case, strategy_id, market, reservations, recorder, events)


async def test_a_long_opening_against_another_strategys_short_is_refused_and_reserves_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = _rig(opens_long=True, holdings=(HeldSide(OTHER_STRATEGY, long=False),))
    signal_id, delivery_id = uuid4(), uuid4()

    with caplog.at_level("WARNING"):
        result = await rig.use_case.allocate(rig.command(signal_id, delivery_id))

    assert result.outcome is DecisionOutcome.SKIP
    assert result.skip_reason == "OPPOSITE_POSITION_HELD"
    assert result.granted == Decimal("0")
    assert result.reservation_id is None
    assert rig.reservations.inserted == []

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    for part in (
        str(delivery_id),
        str(signal_id),
        str(rig.strategy_id),
        str(OTHER_STRATEGY),
        "STXUSDT.P",
        "pionex/spot/USDT",
        "no capital reserved",
        "OPPOSITE_POSITION_HELD",
    ):
        assert part in warnings[0], part
    assert rig.recorder.calls == [(delivery_id, "OPPOSITE_POSITION_HELD", warnings[0])]
    assert rig.holdings.asked == [(OWNER_ID, "pionex", "spot", "USDT", signal_id)]


async def test_a_short_opening_against_another_strategys_long_is_refused() -> None:
    rig = _rig(opens_long=False, holdings=(HeldSide(OTHER_STRATEGY, long=True),))

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert result.skip_reason == "OPPOSITE_POSITION_HELD"
    assert rig.reservations.inserted == []


async def test_the_holdings_are_read_after_the_lock_and_the_refusal_staged_before_the_commit() -> (
    None
):
    rig = _rig(opens_long=True, holdings=(HeldSide(OTHER_STRATEGY, long=False),))

    await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert rig.events == ["lock", "market_holdings", "commit"]


async def test_a_long_opening_beside_another_strategys_long_is_refused_and_reserves_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """MT.6 (S8): both venues' stops cover the whole position, so two strategies on one
    side would share one stop at the exchange."""
    rig = _rig(opens_long=True, holdings=(HeldSide(OTHER_STRATEGY, long=True),))
    signal_id, delivery_id = uuid4(), uuid4()

    with caplog.at_level("WARNING"):
        result = await rig.use_case.allocate(rig.command(signal_id, delivery_id))

    assert result.outcome is DecisionOutcome.SKIP
    assert result.skip_reason == "SAME_SIDE_POSITION_HELD"
    assert result.granted == Decimal("0")
    assert result.reservation_id is None
    assert rig.reservations.inserted == []

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    for part in (
        str(delivery_id),
        str(signal_id),
        str(rig.strategy_id),
        str(OTHER_STRATEGY),
        "STXUSDT.P",
        "pionex/spot/USDT",
        "same side",
        "no capital reserved",
        "SAME_SIDE_POSITION_HELD",
    ):
        assert part in warnings[0], part
    assert rig.recorder.calls == [(delivery_id, "SAME_SIDE_POSITION_HELD", warnings[0])]
    assert rig.events == ["lock", "market_holdings", "commit"]


async def test_a_short_opening_beside_another_strategys_short_is_refused() -> None:
    rig = _rig(opens_long=False, holdings=(HeldSide(OTHER_STRATEGY, long=False),))

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert result.skip_reason == "SAME_SIDE_POSITION_HELD"
    assert rig.reservations.inserted == []


async def test_other_strategies_on_both_sides_refuse_with_the_opposite_code() -> None:
    rig = _rig(
        opens_long=True,
        holdings=(
            HeldSide(UUID("00000000-0000-0000-0000-000000000001"), long=True),
            HeldSide(OTHER_STRATEGY, long=False),
        ),
    )

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert result.skip_reason == "OPPOSITE_POSITION_HELD"
    assert [call[1] for call in rig.recorder.calls] == ["OPPOSITE_POSITION_HELD"]


async def test_the_strategys_own_allocation_on_the_same_side_does_not_refuse_it() -> None:
    """The strategy's own position is ``HoldingGuard``'s concern, not this rule's."""
    rig = _rig(opens_long=True, holdings=())
    rig.holdings.holdings = (HeldSide(rig.strategy_id, long=True),)

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert result.skip_reason is None
    assert len(rig.reservations.inserted) == 1
    assert rig.recorder.calls == []


async def test_the_strategys_own_opposite_allocation_does_not_refuse_its_reverse() -> None:
    rig = _rig(opens_long=True, holdings=())
    rig.holdings.holdings = (HeldSide(rig.strategy_id, long=False),)

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert result.skip_reason is None
    assert len(rig.reservations.inserted) == 1


async def test_a_simulated_opening_is_never_refused_and_never_asks() -> None:
    rig = _rig(
        opens_long=True,
        holdings=(HeldSide(OTHER_STRATEGY, long=False), HeldSide(uuid4(), long=True)),
        mode=Mode.SIMULATION,
    )

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4(), mode=Mode.SIMULATION))

    assert result.skip_reason is None
    assert len(rig.reservations.inserted) == 1
    assert rig.holdings.asked == []


async def test_nothing_held_on_the_market_reserves_as_before() -> None:
    rig = _rig(opens_long=False, holdings=())

    result = await rig.use_case.allocate(rig.command(uuid4(), uuid4()))

    assert result.outcome is DecisionOutcome.FULL
    assert len(rig.reservations.inserted) == 1
