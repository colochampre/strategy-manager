"""What the billing use cases need from storage (paid-plans PP.5a, D20)."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from strategy_manager.billing.domain.account import BillingAccount, Entry, RenewalOutcome
from strategy_manager.billing.domain.deposit import AssignedAddress, Network
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.purchase import Standing


class CommitPort(Protocol):
    async def commit(self) -> None: ...


class BillingStore(Protocol):
    """Every operation of one user's billing goes through ``lock`` first, inside one
    transaction: it takes the user's ``billing_accounts`` row, creating it when there is
    none. The user row (``standing``) is taken after it, always in that order."""

    async def lock(self, user_id: UUID, *, include_deleted: bool = False) -> BillingAccount | None:
        """The account, locked until the transaction ends. ``None`` for a user that does
        not exist, or was deleted unless ``include_deleted``: only a payment, which is
        money already sent, reaches a deleted account."""
        ...

    async def is_deleted(self, user_id: UUID) -> bool: ...

    async def standing(self, user_id: UUID) -> Standing:
        """The stored plan and date, locking the user row."""
        ...

    async def last_purchase_period(self, user_id: UUID) -> Period | None:
        """The period of the last purchase; ``None`` when there is none (a plan the admin
        assigned)."""
        ...

    async def payment_exists(self, network: str, tx_id: str) -> bool: ...

    async def renewal_not_done_exists(self, user_id: UUID, plan_until: datetime) -> bool:
        """Whether a ``RENEWAL_NOT_DONE`` row names that plan date: the date was tried."""
        ...

    async def save_account(self, user_id: UUID, account: BillingAccount, now: datetime) -> None: ...

    async def set_standing(self, user_id: UUID, standing: Standing) -> None: ...

    async def append(self, user_id: UUID, entry: Entry) -> None: ...


class PlanRenewals(Protocol):
    """What the renewal job runs on: the users it may renew, and the renewal of one."""

    async def candidates(self, now: datetime) -> list[UUID]:
        """The users a renewal may be due for, read with no lock: the renewal is on, a paid
        plan has reached its date and is still in its grace, the account is not deleted, and
        no ``RENEWAL_NOT_DONE`` row names that date. Each is checked again under its lock."""
        ...

    async def renew(self, user_id: UUID, now: datetime) -> RenewalOutcome:
        """One user's renewal, in a transaction of its own: committed when it returns, rolled
        back when it raises."""
        ...


class DepositAddressStore(Protocol):
    """The addresses given to users. An address is written once and never changed."""

    async def user_exists(self, user_id: UUID) -> bool:
        """``False`` for a user that does not exist or was deleted."""
        ...

    async def address_of(self, user_id: UUID, network: Network) -> AssignedAddress | None: ...

    async def lock_network(self, network: Network) -> None:
        """A per-network transaction advisory lock, held until the transaction ends: the
        next index is read and written under it, so two users never get the same one."""
        ...

    async def next_index(self, network: Network) -> int:
        """The highest index given on the network plus one; ``0`` when none was given."""
        ...

    async def add(self, user_id: UUID, address: AssignedAddress, now: datetime) -> None: ...


class BillingReader(Protocol):
    """Reads for the screen: no lock, no write."""

    async def deposit_addresses(self, user_id: UUID) -> list[AssignedAddress]:
        """The addresses given to the user, one per network at most, by network."""
        ...

    async def account(self, user_id: UUID) -> BillingAccount: ...

    async def standing(self, user_id: UUID) -> Standing: ...

    async def last_purchase_period(self, user_id: UUID) -> Period | None: ...

    async def entries(self, user_id: UUID, limit: int) -> list[Entry]: ...
