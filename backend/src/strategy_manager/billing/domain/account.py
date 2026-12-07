"""A user's balance, renewal settings and armed purchase, and the ledger of the balance
(paid-plans D14-D16, D20).

Every movement of the balance is a ledger row that is never changed, and each keeps the
balance after it, never below zero.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from strategy_manager.billing.domain.period import Period
from strategy_manager.identity.domain.plan import Plan


class EntryKind(StrEnum):
    PAYMENT = "PAYMENT"
    PURCHASE = "PURCHASE"
    MOVE_UP = "MOVE_UP"
    #: A renewal the balance did not cover: nothing is drawn (amount zero), and the row keeps
    #: the plan, period, price and balance of that moment, and the date it tried (D24).
    RENEWAL_NOT_DONE = "RENEWAL_NOT_DONE"


class RenewalOutcome(StrEnum):
    """What the renewal of one user came to (D24)."""

    #: The plan was bought from the balance.
    RENEWED = "RENEWED"
    #: The balance did not cover it; nothing was drawn and the date was marked as tried.
    NOT_DONE = "NOT_DONE"
    #: Nothing was due, or the user's settings or standing no longer ask for one.
    SKIPPED = "SKIPPED"


@dataclass(frozen=True, slots=True)
class Armed:
    """The one purchase waiting for the balance to cover it."""

    plan: Plan
    period: Period


@dataclass(frozen=True, slots=True)
class BillingAccount:
    balance: Decimal
    auto_renew: bool
    renewal_period: Period
    #: The plan the next renewal buys, lower than the plan in force. ``None``: the same plan.
    renewal_plan: Plan | None
    armed: Armed | None

    @classmethod
    def empty(cls) -> "BillingAccount":
        return cls(Decimal(0), False, Period.MONTH, None, None)

    def with_balance(self, balance: Decimal) -> "BillingAccount":
        if balance < 0:
            raise ValueError("the balance never goes below zero")
        return replace(self, balance=balance)


@dataclass(frozen=True, slots=True)
class Entry:
    """One row of the ledger, as it is appended."""

    kind: EntryKind
    amount: Decimal
    balance_after: Decimal
    created_at: datetime
    plan: Plan | None = None
    period: Period | None = None
    #: A payment's armed purchase's price at that moment, or the price a renewal not done
    #: would have drawn; ``None`` on every other row.
    armed_price: Decimal | None = None
    plan_until_before: datetime | None = None
    plan_until_after: datetime | None = None
    automatic: bool = False
    network: str | None = None
    tx_id: str | None = None
