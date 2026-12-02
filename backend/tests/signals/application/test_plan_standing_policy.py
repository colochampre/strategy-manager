"""``PlanStandingPolicy`` fills ``StrategyPolicySnapshot.strategy_out_of_plan`` from the
plan standing of THE STRATEGY (paid-plans PP.3b, S4), keeping every other field of the
policy it wraps."""

from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

import pytest

from strategy_manager.strategies.application.plan_standing_policy import PlanStandingPolicy
from tests.signals.application.test_process_signal import FakeStrategyPolicyPort, _snapshot


@dataclass
class _Standing:
    out: set[UUID] = field(default_factory=set)
    asked: list[UUID] = field(default_factory=list)

    async def strategy_out_of_plan(self, strategy_id: UUID) -> bool:
        self.asked.append(strategy_id)
        return strategy_id in self.out


@pytest.mark.parametrize("out", [True, False])
async def test_it_carries_the_standing_of_the_strategy_asked_about(out: bool) -> None:
    inner = _snapshot(stop_loss_pct=Decimal("12"), author_suspended=True)
    standing = _Standing(out={inner.strategy_id} if out else set())

    policy = await PlanStandingPolicy(FakeStrategyPolicyPort(inner), standing).policy_for(
        inner.strategy_id
    )

    assert policy.strategy_out_of_plan is out
    assert standing.asked == [inner.strategy_id]
    # Every other field is the wrapped policy's own, the suspension included.
    assert policy.author_suspended is True
    assert policy.stop_loss_pct == Decimal("12")
    assert policy.author_id == inner.author_id
    assert policy.allowed_pairs == inner.allowed_pairs
