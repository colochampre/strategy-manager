"""What the billing use cases need from storage (paid-plans PP.5a, D20)."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from strategy_manager.billing.domain.account import BillingAccount, Entry
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.purchase import Standing


class CommitPort(Protocol):
    async def commit(self) -> None: ...


class BillingStore(Protocol):
    """Every operation of one user's billing goes through ``lock`` first, inside one
    transaction: it takes the user's ``billing_accounts`` row, creating it when there is
    none. The user row (``standing``) is taken after it, always in that order."""

    async def lock(self, user_id: UUID) -> BillingAccount | None:
        """The account, locked until the transaction ends. ``None`` for a user that does
        not exist or was deleted."""
        ...

    async def standing(self, user_id: UUID) -> Standing:
        """The stored plan and date, locking the user row."""
        ...

    async def last_purchase_period(self, user_id: UUID) -> Period | None:
        """The period of the last purchase; ``None`` when there is none (a plan the admin
        assigned)."""
        ...

    async def payment_exists(self, network: str, tx_id: str) -> bool: ...

    async def save_account(self, user_id: UUID, account: BillingAccount, now: datetime) -> None: ...

    async def set_standing(self, user_id: UUID, standing: Standing) -> None: ...

    async def append(self, user_id: UUID, entry: Entry) -> None: ...


class BillingReader(Protocol):
    """Reads for the screen: no lock, no write."""

    async def account(self, user_id: UUID) -> BillingAccount: ...

    async def standing(self, user_id: UUID) -> Standing: ...

    async def last_purchase_period(self, user_id: UUID) -> Period | None: ...

    async def entries(self, user_id: UUID, limit: int) -> list[Entry]: ...
