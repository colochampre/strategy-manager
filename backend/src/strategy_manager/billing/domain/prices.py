"""What each paid plan costs for each period, in USDT (paid-plans D12)."""

from dataclasses import dataclass
from decimal import Decimal

from strategy_manager.billing.domain.period import Period
from strategy_manager.identity.domain.plan import Plan


@dataclass(frozen=True, slots=True)
class Prices:
    table: dict[tuple[Plan, Period], Decimal]

    def of(self, plan: Plan, period: Period) -> Decimal:
        """Raises ``KeyError`` for a plan with no price: Free."""
        return self.table[(plan, period)]
