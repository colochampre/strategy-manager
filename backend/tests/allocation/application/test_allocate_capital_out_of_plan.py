"""An opening on a strategy past its author's plan, or through a subscription past its
subscriber's, reserves nothing once the pool lock is held (paid-plans PP.3b, S4).

Both are read in the lock because the standing can change after ``ProcessDelivery``'s
plain reads (the author enables another strategy, the subscriber subscribes again). The
outcome is a recorded skip, never a raise: a retry would only be refused again. Closes
never reach ``AllocateCapital``.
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
    AlwaysEnabledPool,
    AnyKeyTrades,
    FixedUserMode,
    RecordingSkipRecorder,
    ScriptedDeliveryPlan,
    ScriptedMarketHoldings,
)
from tests.owner import OWNER_ID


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
    reservations: FakeReservationRepository
    recorder: RecordingSkipRecorder
    plan: ScriptedDeliveryPlan
    events: list[str]

    def command(self, delivery_id: UUID) -> AllocateCommand:
        return AllocateCommand(
            signal_id=uuid4(),
            strategy_id=self.strategy_id,
            requested=Money(amount=Decimal("200"), currency=Currency.USDT),
            user_id=OWNER_ID,
            delivery_id=delivery_id,
            pre_checked_mode=Mode.LIVE,
        )


def _rig(
    *,
    strategy_out_of_plan: bool = False,
    subscription_out_of_plan: bool = False,
    author_suspended: bool = False,
    subscription_active: bool = True,
) -> _Rig:
    events: list[str] = []
    strategy_id = uuid4()
    reservations = FakeReservationRepository()
    recorder = RecordingSkipRecorder()
    plan = ScriptedDeliveryPlan(out_of_plan=subscription_out_of_plan, events=events)
    use_case = AllocateCapital(
        strategy_policy=FakeStrategyPolicyPort(
            _enabled_snapshot(
                strategy_id=strategy_id,
                strategy_out_of_plan=strategy_out_of_plan,
                author_suspended=author_suspended,
            )
        ),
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
        pool_status=AlwaysEnabledPool(),
        user_mode=FixedUserMode(events=events),
        trade_capability=AnyKeyTrades(),
        subscription_state=ActiveSubscription(active=subscription_active, events=events),
        market_holdings=ScriptedMarketHoldings(),
        delivery_plan=plan,
    )
    return _Rig(use_case, strategy_id, reservations, recorder, plan, events)


async def test_a_strategy_out_of_plan_reserves_nothing_and_records_the_skip(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = _rig(strategy_out_of_plan=True)
    delivery_id = uuid4()

    with caplog.at_level("WARNING"):
        result = await rig.use_case.allocate(rig.command(delivery_id))

    assert result.outcome is DecisionOutcome.SKIP
    assert result.skip_reason == "STRATEGY_OUT_OF_PLAN"
    assert result.granted == Decimal("0") and result.reservation_id is None
    assert rig.reservations.inserted == []
    [call] = rig.recorder.calls
    assert call[:2] == (delivery_id, "STRATEGY_OUT_OF_PLAN")
    assert "no capital reserved" in call[2]
    assert [r.levelname for r in caplog.records if "STRATEGY_OUT_OF_PLAN" in r.getMessage()] == [
        "WARNING"
    ]
    assert rig.events[-1] == "commit"


async def test_a_subscription_out_of_plan_reserves_nothing_and_records_the_skip(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = _rig(subscription_out_of_plan=True)
    delivery_id = uuid4()

    with caplog.at_level("WARNING"):
        result = await rig.use_case.allocate(rig.command(delivery_id))

    assert result.outcome is DecisionOutcome.SKIP
    assert result.skip_reason == "SUBSCRIPTION_OUT_OF_PLAN"
    assert result.reservation_id is None
    assert rig.reservations.inserted == []
    [call] = rig.recorder.calls
    assert call[:2] == (delivery_id, "SUBSCRIPTION_OUT_OF_PLAN")
    assert "no capital reserved" in call[2]
    assert [
        r.levelname for r in caplog.records if "SUBSCRIPTION_OUT_OF_PLAN" in r.getMessage()
    ] == ["WARNING"]
    assert rig.plan.asked == [delivery_id]
    assert rig.events[-1] == "commit"


async def test_the_subscriptions_standing_is_read_after_the_lock() -> None:
    rig = _rig(subscription_out_of_plan=True)

    await rig.use_case.allocate(rig.command(uuid4()))

    assert rig.events.index("lock") < rig.events.index("delivery_plan")


async def test_a_suspended_author_is_named_before_an_out_of_plan_strategy() -> None:
    rig = _rig(strategy_out_of_plan=True, author_suspended=True)

    result = await rig.use_case.allocate(rig.command(uuid4()))

    assert result.skip_reason == "AUTHOR_SUSPENDED"


async def test_a_strategy_out_of_plan_is_named_before_a_subscription_out_of_plan() -> None:
    rig = _rig(strategy_out_of_plan=True, subscription_out_of_plan=True)

    result = await rig.use_case.allocate(rig.command(uuid4()))

    assert result.skip_reason == "STRATEGY_OUT_OF_PLAN"


async def test_a_subscription_that_left_is_named_before_its_plan() -> None:
    rig = _rig(subscription_out_of_plan=True, subscription_active=False)

    result = await rig.use_case.allocate(rig.command(uuid4()))

    assert result.skip_reason == "SUBSCRIPTION_NOT_ACTIVE"


async def test_a_strategy_and_a_subscription_within_the_plan_open_as_before() -> None:
    rig = _rig()

    result = await rig.use_case.allocate(rig.command(uuid4()))

    assert result.outcome is not DecisionOutcome.SKIP
    assert len(rig.reservations.inserted) == 1
    assert rig.recorder.calls == []
