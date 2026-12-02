"""``PlanStandingPolicy``: fills ``StrategyPolicySnapshot.strategy_out_of_plan``
(paid-plans PP.3b, S4).

A strategy that ranks past its author's plan opens nothing for EVERY subscriber, and its
closes keep running, as for a suspended author (``AuthorStandingPolicy``). It is computed,
never stored, and the strategy is deliberately NOT disabled: the sweep closes at market
whatever sits on a disabled strategy, which would sell the subscribers' positions.

It wraps whichever ``StrategyPolicyPort`` a composition root already has, so both reads of
the policy see it: ``ProcessDelivery``'s, before the lock, and ``AllocateCapital``'s, in
it. The snapshot's field defaults to ``False``, which makes a root that forgets to wrap its
port fail silently; ``tests/signals/infrastructure/test_out_of_plan_integration.py`` goes
through ``main``'s own composition for that reason.
"""

from dataclasses import replace
from typing import Protocol
from uuid import UUID

from strategy_manager.allocation.application.ports import (
    StrategyPolicyPort,
    StrategyPolicySnapshot,
)


class StrategyPlanStandingPort(Protocol):
    async def strategy_out_of_plan(self, strategy_id: UUID) -> bool:
        """Whether the strategy is active and ranks past its author's limit. A plain read,
        never a row lock: the policy is read before the pool's advisory lock too, and a
        row lock there would invert the order (pool lock first, row locks after)."""
        ...


class PlanStandingPolicy:
    """Implements ``allocation.application.StrategyPolicyPort``."""

    def __init__(self, inner: StrategyPolicyPort, standing: StrategyPlanStandingPort) -> None:
        self._inner = inner
        self._standing = standing

    async def policy_for(self, strategy_id: UUID) -> StrategyPolicySnapshot:
        policy = await self._inner.policy_for(strategy_id)
        return replace(
            policy, strategy_out_of_plan=await self._standing.strategy_out_of_plan(strategy_id)
        )
