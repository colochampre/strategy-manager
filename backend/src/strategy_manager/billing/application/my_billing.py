"""What the Plan view reads about the balance (paid-plans PP.5a, D13-D16, D18)."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from strategy_manager.billing.application.ports import BillingReader
from strategy_manager.billing.domain.account import Entry
from strategy_manager.billing.domain.deposit import AssignedAddress
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.domain.purchase import BillingRefusedError, Standing, move_up, rank
from strategy_manager.identity.domain.plan import Plan

#: How many ledger rows the view reads, newest first.
ENTRIES_LIMIT = 50


@dataclass(frozen=True, slots=True)
class ArmedView:
    plan: Plan
    period: Period
    price: Decimal
    #: The price less the balance, never below zero.
    missing: Decimal


@dataclass(frozen=True, slots=True)
class MoveUpPreview:
    """What moving up would leave: the plan and the date, with nothing charged."""

    plan: Plan
    until: datetime


@dataclass(frozen=True, slots=True)
class MyBilling:
    balance: Decimal
    prices: dict[Plan, dict[Period, Decimal]]
    auto_renew: bool
    renewal_period: Period
    renewal_plan: Plan | None
    armed: ArmedView | None
    last_purchase_period: Period | None
    move_up: MoveUpPreview | None
    entries: list[Entry]
    #: The addresses already given to the user, one per network at most (PP.5b, D21).
    deposit_addresses: list[AssignedAddress]


class ReadMyBilling:
    def __init__(self, reader: BillingReader, prices: Prices) -> None:
        self._reader = reader
        self._prices = prices

    async def execute(self, user_id: UUID, now: datetime) -> MyBilling:
        account = await self._reader.account(user_id)
        standing = await self._reader.standing(user_id)
        last_period = await self._reader.last_purchase_period(user_id)
        armed = None
        if account.armed is not None:
            price = self._prices.of(account.armed.plan, account.armed.period)
            armed = ArmedView(
                account.armed.plan,
                account.armed.period,
                price,
                max(price - account.balance, Decimal(0)),
            )
        return MyBilling(
            balance=account.balance,
            prices={
                plan: {period: self._prices.of(plan, period) for period in Period}
                for plan in (Plan.PRO, Plan.PREMIUM)
            },
            auto_renew=account.auto_renew,
            renewal_period=account.renewal_period,
            renewal_plan=account.renewal_plan,
            armed=armed,
            last_purchase_period=last_period,
            move_up=self._preview(standing.plan, standing.until, last_period, now),
            entries=await self._reader.entries(user_id, ENTRIES_LIMIT),
            deposit_addresses=await self._reader.deposit_addresses(user_id),
        )

    def _preview(
        self, plan: Plan, until: datetime | None, last_period: Period | None, now: datetime
    ) -> MoveUpPreview | None:
        """For a running plan below Premium: the next one up, and its date. Nothing during
        the grace or on Free, where there is no time left to convert."""
        if plan is Plan.FREE or rank(plan) >= rank(Plan.PREMIUM):
            return None
        target = Plan.PREMIUM
        try:
            moved = move_up(
                standing=Standing(plan, until),
                to=target,
                last_period=last_period,
                prices=self._prices,
                now=now,
            )
        except BillingRefusedError:
            return None
        assert moved.until is not None
        return MoveUpPreview(target, moved.until)
