"""An opening on a strategy past its author's plan, or through a subscription past its
subscriber's, is refused before the pool lock, and again in it (paid-plans PP.3b, S4).

Built like the suspension tests of ``test_process_delivery.py``: a REJECTED delivery with
its own reason, and the subscriber's safety event on the same commit. Closes are never
refused, and the close half of a reverse keeps running.
"""

from dataclasses import replace

from strategy_manager.shared.domain.safety_event import NewSafetyEvent, SafetyEventKind
from tests.allocation.fakes import ScriptedDeliveryPlan
from tests.signals.application.test_process_delivery import (
    AUTHOR,
    DELIVERY,
    SIGNAL,
    SUBSCRIBER,
    SUBSCRIPTION,
    _close_context,
    _CommitSeeingEvents,
    _reverse_context,
    _rig,
)
from tests.signals.application.test_process_signal import (
    FakeStrategyPolicyPort,
    _open_long_context,
    _snapshot,
)

_STRATEGY_REASON = "STRATEGY_OUT_OF_PLAN"
_SUBSCRIPTION_REASON = "SUBSCRIPTION_OUT_OF_PLAN"


async def test_an_opening_on_a_strategy_out_of_plan_is_refused_before_any_capital() -> None:
    context = replace(_open_long_context(), symbol="SOLUSDT.P")
    policy = _snapshot(
        author_id=AUTHOR, strategy_out_of_plan=True, allowed_pairs=frozenset({"SOLUSDT"})
    )
    rig = _rig(context, policy=policy)
    commit = _CommitSeeingEvents(rig.safety_events)
    rig.handler._commit = commit  # type: ignore[assignment]

    result = await rig.handler.handle(DELIVERY, "open")

    assert result.executed is False
    assert result.refused is not None and _STRATEGY_REASON in result.refused
    assert rig.allocate.calls == [] and rig.place.calls == []
    assert [outcome.reason for _, outcome in rig.outcomes.calls] == [_STRATEGY_REASON]
    # The subscriber's own event: the subscriber is who is refused.
    assert rig.safety_events.recorded == [
        NewSafetyEvent(
            user_id=SUBSCRIBER,
            kind=SafetyEventKind.OPENING_REFUSED_STRATEGY_OUT_OF_PLAN,
            strategy_id=context.strategy_id,
            allocation_id=None,
            exchange="pionex",
            venue="spot",
            symbol="SOLUSDT",
            detail={},
            delivery_id=DELIVERY,
        )
    ]
    assert commit.staged_at_commit == [1]


async def test_an_opening_through_a_subscription_out_of_plan_is_refused_before_any_capital() -> (
    None
):
    context = replace(_open_long_context(), symbol="SOLUSDT.P")
    policy = _snapshot(author_id=AUTHOR, allowed_pairs=frozenset({"SOLUSDT"}))
    rig = _rig(context, policy=policy, subscription_out_of_plan=True)
    commit = _CommitSeeingEvents(rig.safety_events)
    rig.handler._commit = commit  # type: ignore[assignment]

    result = await rig.handler.handle(DELIVERY, "open")

    assert result.executed is False
    assert result.refused is not None and _SUBSCRIPTION_REASON in result.refused
    assert rig.allocate.calls == [] and rig.place.calls == []
    assert [outcome.reason for _, outcome in rig.outcomes.calls] == [_SUBSCRIPTION_REASON]
    assert rig.safety_events.recorded == [
        NewSafetyEvent(
            user_id=SUBSCRIBER,
            kind=SafetyEventKind.OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN,
            strategy_id=context.strategy_id,
            allocation_id=None,
            exchange="pionex",
            venue="spot",
            symbol="SOLUSDT",
            detail={},
            delivery_id=DELIVERY,
        )
    ]
    assert commit.staged_at_commit == [1]


async def test_the_subscription_asked_about_is_the_deliverys_own() -> None:
    rig = _rig(_open_long_context(), policy=_snapshot(author_id=AUTHOR))

    await rig.handler.handle(DELIVERY, "open")

    assert rig.handler._plan_standing.asked == [SUBSCRIPTION]  # type: ignore[attr-defined]


async def test_a_suspended_author_is_named_before_a_strategy_out_of_plan() -> None:
    rig = _rig(
        _open_long_context(),
        policy=_snapshot(author_id=AUTHOR, author_suspended=True, strategy_out_of_plan=True),
    )

    await rig.handler.handle(DELIVERY, "open")

    assert [outcome.reason for _, outcome in rig.outcomes.calls] == ["AUTHOR_SUSPENDED"]


async def test_a_strategy_out_of_plan_is_named_before_a_subscription_out_of_plan() -> None:
    rig = _rig(
        _open_long_context(),
        policy=_snapshot(author_id=AUTHOR, strategy_out_of_plan=True),
        subscription_out_of_plan=True,
    )

    await rig.handler.handle(DELIVERY, "open")

    assert [outcome.reason for _, outcome in rig.outcomes.calls] == [_STRATEGY_REASON]


async def test_the_open_half_of_a_continuation_out_of_plan_is_refused() -> None:
    rig = _rig(_open_long_context(), subscription_out_of_plan=True)

    result = await rig.handler.open_now(DELIVERY)

    assert result.executed is False
    assert rig.allocate.calls == [] and rig.place.calls == []
    assert [outcome.reason for _, outcome in rig.outcomes.calls] == [_SUBSCRIPTION_REASON]
    assert [event.kind for event in rig.safety_events.recorded] == [
        SafetyEventKind.OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN
    ]


async def test_a_close_executes_whatever_the_plan_says() -> None:
    rig = _rig(
        _close_context(),
        policy=_snapshot(author_id=AUTHOR, strategy_out_of_plan=True),
        subscription_out_of_plan=True,
    )

    result = await rig.handler.handle(DELIVERY, "close")

    assert result.executed is True
    assert [call.signal_id for call in rig.close.calls] == [SIGNAL]
    assert rig.outcomes.calls == [] and rig.safety_events.recorded == []


async def test_a_reverse_out_of_plan_closes_and_refuses_the_new_side() -> None:
    rig = _rig(
        _reverse_context(),
        policy=_snapshot(author_id=AUTHOR, strategy_out_of_plan=True),
    )

    closed = await rig.handler.handle(DELIVERY, "close")
    opened = await rig.handler.handle(DELIVERY, "open")

    assert closed.executed is True
    assert [call.signal_id for call in rig.close.calls] == [SIGNAL]
    assert opened.executed is False
    assert rig.place.calls == []
    assert [outcome.reason for _, outcome in rig.outcomes.calls] == [_STRATEGY_REASON]


async def test_within_the_plan_still_opens() -> None:
    rig = _rig(_open_long_context(), policy=_snapshot(author_id=AUTHOR))

    result = await rig.handler.handle(DELIVERY, "open")

    assert result.executed is True
    assert rig.safety_events.recorded == []


async def test_a_strategy_pushed_out_of_plan_in_the_lock_writes_the_subscribers_event() -> None:
    """The plain read said "within the plan"; the lock said otherwise. ``AllocateCapital``
    records the REJECTED skip, and ``ProcessDelivery`` writes the event the panel shows."""
    rig = _rig(_open_long_context())
    rig.allocate._inner._strategy_policy = FakeStrategyPolicyPort(  # type: ignore[attr-defined]
        _snapshot(author_id=AUTHOR, strategy_out_of_plan=True)
    )

    result = await rig.handler.handle(DELIVERY, "open")

    assert result.executed is False
    assert rig.place.calls == []
    assert [event.kind for event in rig.safety_events.recorded] == [
        SafetyEventKind.OPENING_REFUSED_STRATEGY_OUT_OF_PLAN
    ]
    assert rig.safety_events.recorded[0].delivery_id == DELIVERY


async def test_a_subscription_pushed_out_of_plan_in_the_lock_writes_the_subscribers_event() -> (
    None
):
    rig = _rig(_open_long_context())
    rig.allocate._inner._delivery_plan = ScriptedDeliveryPlan(out_of_plan=True)  # type: ignore[attr-defined]

    result = await rig.handler.handle(DELIVERY, "open")

    assert result.executed is False
    assert rig.place.calls == []
    assert [event.kind for event in rig.safety_events.recorded] == [
        SafetyEventKind.OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN
    ]
    assert rig.safety_events.recorded[0].delivery_id == DELIVERY
