"""Buying a plan from the balance, moving up, the renewal settings and crediting a payment
(paid-plans PP.5a, S8, D14-D16, D20).

Each use case is ONE transaction: it takes the user's ``billing_accounts`` row first
(``BillingStore.lock``) and the user row after it, so two operations of one user queue,
and the balance read, the decision and the write cannot interleave. A refusal raises
``BillingRefusedError`` before anything is written; the caller rolls the transaction back.
"""

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from strategy_manager.billing.application.ports import BillingStore, CommitPort
from strategy_manager.billing.domain.account import Armed, BillingAccount, Entry, EntryKind
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.domain.purchase import (
    BillingRefusal,
    BillingRefusedError,
    Standing,
    check_renewal,
    move_up,
    purchase,
)
from strategy_manager.identity.domain.plan import Plan, effective_plan

logger = logging.getLogger(__name__)


async def _locked(store: BillingStore, user_id: UUID) -> BillingAccount:
    account = await store.lock(user_id)
    if account is None:
        raise BillingRefusedError(BillingRefusal.USER_NOT_FOUND)
    return account


async def _buy(
    store: BillingStore,
    user_id: UUID,
    account: BillingAccount,
    standing: Standing,
    *,
    plan: Plan,
    period: Period,
    prices: Prices,
    now: datetime,
) -> None:
    """Draws the price from the balance and sets the plan and its date. The caller checked
    that the balance covers the price; a purchase clears the armed one and a move down
    chosen before (D20)."""
    last_period = await store.last_purchase_period(user_id)
    bought = purchase(
        standing=standing,
        plan=plan,
        period=period,
        last_period=last_period,
        prices=prices,
        now=now,
    )
    price = prices.of(plan, period)
    balance = account.balance - price
    await store.set_standing(user_id, bought)
    await store.append(
        user_id,
        Entry(
            kind=EntryKind.PURCHASE,
            amount=-price,
            balance_after=balance,
            created_at=now,
            plan=plan,
            period=period,
            plan_until_before=standing.until,
            plan_until_after=bought.until,
        ),
    )
    await store.save_account(
        user_id, replace(account.with_balance(balance), armed=None, renewal_plan=None), now
    )


@dataclass(frozen=True, slots=True)
class PurchaseOutcome:
    bought: bool
    #: What the balance lacks for the purchase, zero when it was bought.
    missing: Decimal


class ArmPurchase:
    """Paying a plan: bought at once when the balance covers it, otherwise armed, replacing
    any other, until a credited payment covers it (D16, D20)."""

    def __init__(self, store: BillingStore, prices: Prices, commit: CommitPort) -> None:
        self._store = store
        self._prices = prices
        self._commit = commit

    async def execute(
        self, user_id: UUID, plan: Plan, period: Period, now: datetime
    ) -> PurchaseOutcome:
        account = await _locked(self._store, user_id)
        standing = await self._store.standing(user_id)
        # The same rules as buying, checked when it is armed: a refusal arms nothing.
        purchase(
            standing=standing,
            plan=plan,
            period=period,
            last_period=await self._store.last_purchase_period(user_id),
            prices=self._prices,
            now=now,
        )
        price = self._prices.of(plan, period)
        if account.balance >= price:
            await _buy(
                self._store,
                user_id,
                account,
                standing,
                plan=plan,
                period=period,
                prices=self._prices,
                now=now,
            )
            outcome = PurchaseOutcome(bought=True, missing=Decimal(0))
        else:
            await self._store.save_account(
                user_id, replace(account, armed=Armed(plan, period)), now
            )
            outcome = PurchaseOutcome(bought=False, missing=price - account.balance)
        await self._commit.commit()
        return outcome


class CancelArmedPurchase:
    """Nothing expires, so an armed purchase waits until it is bought or cancelled."""

    def __init__(self, store: BillingStore, commit: CommitPort) -> None:
        self._store = store
        self._commit = commit

    async def execute(self, user_id: UUID, now: datetime) -> bool:
        """Whether there was one to cancel."""
        account = await _locked(self._store, user_id)
        had = account.armed is not None
        if had:
            await self._store.save_account(user_id, replace(account, armed=None), now)
        await self._commit.commit()
        return had


class MoveUp:
    """Moving to a higher plan while one runs: at once, converting the time left at the
    ratio of the prices, charging nothing (D15). It clears a move down chosen before."""

    def __init__(self, store: BillingStore, prices: Prices, commit: CommitPort) -> None:
        self._store = store
        self._prices = prices
        self._commit = commit

    async def execute(self, user_id: UUID, plan: Plan, now: datetime) -> Standing:
        account = await _locked(self._store, user_id)
        standing = await self._store.standing(user_id)
        last_period = await self._store.last_purchase_period(user_id)
        moved = move_up(
            standing=standing, to=plan, last_period=last_period, prices=self._prices, now=now
        )
        await self._store.set_standing(user_id, moved)
        await self._store.append(
            user_id,
            Entry(
                kind=EntryKind.MOVE_UP,
                amount=Decimal(0),
                balance_after=account.balance,
                created_at=now,
                plan=plan,
                period=last_period or Period.MONTH,
                plan_until_before=standing.until,
                plan_until_after=moved.until,
            ),
        )
        await self._store.save_account(user_id, replace(account, renewal_plan=None), now)
        await self._commit.commit()
        return moved


class SetRenewal:
    """Turning the renewal on or off, its period and the lower plan the next renewal buys
    (D14, D15). Off by default, and turning it off is cancelling."""

    def __init__(self, store: BillingStore, commit: CommitPort) -> None:
        self._store = store
        self._commit = commit

    async def execute(
        self,
        user_id: UUID,
        *,
        auto_renew: bool,
        period: Period,
        renewal_plan: Plan | None,
        now: datetime,
    ) -> None:
        account = await _locked(self._store, user_id)
        standing = await self._store.standing(user_id)
        check_renewal(
            in_force=effective_plan(standing.plan, standing.until, now), renewal_plan=renewal_plan
        )
        await self._store.save_account(
            user_id,
            replace(
                account, auto_renew=auto_renew, renewal_period=period, renewal_plan=renewal_plan
            ),
            now,
        )
        await self._commit.commit()


@dataclass(frozen=True, slots=True)
class CreditOutcome:
    credited: bool
    purchased: bool


class CreditPayment:
    """A payment the scanner read: credited once by its network and transaction, whatever
    its amount (S8), and the armed purchase made when the balance now covers it.

    The money was sent, so a deleted account's payment is recorded and credited all the
    same (S8) and buys nothing: a deleted user's plan is not extended, and the armed
    purchase stays as it was. The payment row remembers the purchase that was armed when it
    arrived, so a notice can say it was short, or what it bought, long after the armed
    purchase has changed."""

    def __init__(self, store: BillingStore, prices: Prices, commit: CommitPort) -> None:
        self._store = store
        self._prices = prices
        self._commit = commit

    async def execute(
        self, user_id: UUID, *, amount: Decimal, network: str, tx_id: str, now: datetime
    ) -> CreditOutcome:
        if amount <= 0:
            raise ValueError("a payment adds to the balance")
        if not network or not tx_id:
            raise ValueError("a payment names its network and transaction")
        account = await self._store.lock(user_id, include_deleted=True)
        if account is None:
            raise BillingRefusedError(BillingRefusal.USER_NOT_FOUND)
        if await self._store.payment_exists(network, tx_id):
            await self._commit.commit()
            return CreditOutcome(credited=False, purchased=False)
        deleted = await self._store.is_deleted(user_id)
        balance = account.balance + amount
        armed = None if deleted else account.armed
        await self._store.append(
            user_id,
            Entry(
                kind=EntryKind.PAYMENT,
                amount=amount,
                balance_after=balance,
                created_at=now,
                plan=armed.plan if armed else None,
                period=armed.period if armed else None,
                armed_price=self._prices.of(armed.plan, armed.period) if armed else None,
                network=network,
                tx_id=tx_id,
            ),
        )
        account = account.with_balance(balance)
        purchased = False
        if armed is not None and balance >= self._prices.of(armed.plan, armed.period):
            standing = await self._store.standing(user_id)
            try:
                await _buy(
                    self._store,
                    user_id,
                    account,
                    standing,
                    plan=armed.plan,
                    period=armed.period,
                    prices=self._prices,
                    now=now,
                )
                purchased = True
            except BillingRefusedError as refused:
                # The rule that let it be armed refuses it now (a higher plan was bought
                # meanwhile, say). The payment stays credited and the purchase armed.
                logger.warning("armed purchase not made after a payment: %s", refused.refusal.value)
        if not purchased:
            await self._store.save_account(user_id, account, now)
        await self._commit.commit()
        return CreditOutcome(credited=True, purchased=purchased)
