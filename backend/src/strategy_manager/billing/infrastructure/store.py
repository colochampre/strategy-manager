"""``BillingStore`` and ``BillingReader`` over ``billing_accounts``, ``billing_entries`` and
the plan columns of ``users`` (migration ``0057``).

The store takes the locks in one order everywhere: the user's ``billing_accounts`` row
(``lock``), then the ``users`` row (``standing``). Two operations of the same user
therefore queue on the first, whatever they go on to do.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.billing.domain.account import Armed, BillingAccount, Entry, EntryKind
from strategy_manager.billing.domain.deposit import AssignedAddress
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.purchase import Standing
from strategy_manager.billing.infrastructure.deposit_store import assigned
from strategy_manager.billing.infrastructure.models import (
    BillingAccountRow,
    BillingEntryRow,
    DepositAddressRow,
)
from strategy_manager.identity.domain.plan import GRACE, Plan
from strategy_manager.identity.infrastructure.models import PlanAssignmentRow, UserRow


def _account(row: BillingAccountRow) -> BillingAccount:
    armed = (
        Armed(Plan(row.armed_plan), Period(row.armed_period))
        if row.armed_plan is not None and row.armed_period is not None
        else None
    )
    return BillingAccount(
        balance=row.balance,
        auto_renew=row.auto_renew,
        renewal_period=Period(row.renewal_period),
        renewal_plan=Plan(row.renewal_plan) if row.renewal_plan is not None else None,
        armed=armed,
    )


def _entry(row: BillingEntryRow) -> Entry:
    return Entry(
        kind=EntryKind(row.kind),
        amount=row.amount,
        balance_after=row.balance_after,
        created_at=row.created_at,
        plan=Plan(row.plan) if row.plan is not None else None,
        period=Period(row.period) if row.period is not None else None,
        armed_price=row.armed_price,
        plan_until_before=row.plan_until_before,
        plan_until_after=row.plan_until_after,
        automatic=row.automatic,
        network=row.network,
        tx_id=row.tx_id,
    )


class _Reads:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def last_purchase_period(self, user_id: UUID) -> Period | None:
        """The period of the last purchase, or ``None`` when the admin assigned a plan
        after it: that plan was not bought by any period, so a move up converts it at a
        month's prices (D20)."""
        last = (
            await self._session.execute(
                select(BillingEntryRow.period, BillingEntryRow.created_at)
                .where(
                    BillingEntryRow.user_id == user_id,
                    BillingEntryRow.kind == EntryKind.PURCHASE.value,
                )
                .order_by(BillingEntryRow.seq.desc())
                .limit(1)
            )
        ).first()
        if last is None or last.period is None:
            return None
        assigned_after = (
            await self._session.execute(
                select(PlanAssignmentRow.id)
                .where(
                    PlanAssignmentRow.user_id == user_id,
                    PlanAssignmentRow.assigned_at > last.created_at,
                )
                .limit(1)
            )
        ).first()
        return None if assigned_after is not None else Period(last.period)


class SqlAlchemyBillingStore(_Reads):
    async def lock(self, user_id: UUID, *, include_deleted: bool = False) -> BillingAccount | None:
        exists = select(UserRow.id).where(UserRow.id == user_id)
        if not include_deleted:
            exists = exists.where(UserRow.deleted_at.is_(None))
        if (await self._session.execute(exists)).first() is None:
            return None
        await self._session.execute(
            pg_insert(BillingAccountRow).values(user_id=user_id).on_conflict_do_nothing()
        )
        row = (
            await self._session.execute(
                select(BillingAccountRow)
                .where(BillingAccountRow.user_id == user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return _account(row)

    async def is_deleted(self, user_id: UUID) -> bool:
        deleted_at = (
            await self._session.execute(select(UserRow.deleted_at).where(UserRow.id == user_id))
        ).scalar_one()
        return deleted_at is not None

    async def standing(self, user_id: UUID) -> Standing:
        plan, until = (
            await self._session.execute(
                select(UserRow.plan, UserRow.plan_until)
                .where(UserRow.id == user_id)
                .with_for_update()
            )
        ).one()
        return Standing(Plan(plan), until)

    async def payment_exists(self, network: str, tx_id: str) -> bool:
        found = (
            await self._session.execute(
                select(BillingEntryRow.id).where(
                    BillingEntryRow.network == network, BillingEntryRow.tx_id == tx_id
                )
            )
        ).first()
        return found is not None

    async def renewal_not_done_exists(self, user_id: UUID, plan_until: datetime) -> bool:
        found = (
            await self._session.execute(
                select(BillingEntryRow.id)
                .where(
                    BillingEntryRow.user_id == user_id,
                    BillingEntryRow.kind == EntryKind.RENEWAL_NOT_DONE.value,
                    BillingEntryRow.plan_until_before == plan_until,
                )
                .limit(1)
            )
        ).first()
        return found is not None

    async def save_account(self, user_id: UUID, account: BillingAccount, now: datetime) -> None:
        await self._session.execute(
            update(BillingAccountRow)
            .where(BillingAccountRow.user_id == user_id)
            .values(
                balance=account.balance,
                auto_renew=account.auto_renew,
                renewal_period=account.renewal_period.value,
                renewal_plan=account.renewal_plan.value if account.renewal_plan else None,
                armed_plan=account.armed.plan.value if account.armed else None,
                armed_period=account.armed.period.value if account.armed else None,
                updated_at=now,
            )
        )

    async def set_standing(self, user_id: UUID, standing: Standing) -> None:
        await self._session.execute(
            update(UserRow)
            .where(UserRow.id == user_id)
            .values(plan=standing.plan.value, plan_until=standing.until)
        )

    async def append(self, user_id: UUID, entry: Entry) -> None:
        await self._session.execute(
            insert(BillingEntryRow).values(
                id=uuid4(),
                user_id=user_id,
                kind=entry.kind.value,
                amount=entry.amount,
                balance_after=entry.balance_after,
                plan=entry.plan.value if entry.plan else None,
                period=entry.period.value if entry.period else None,
                armed_price=entry.armed_price,
                plan_until_before=entry.plan_until_before,
                plan_until_after=entry.plan_until_after,
                automatic=entry.automatic,
                network=entry.network,
                tx_id=entry.tx_id,
                created_at=entry.created_at,
            )
        )


class SqlAlchemyRenewalCandidates:
    """Who a renewal may be due for (D24): read with no lock, so the job never queues on a
    user it will not renew. The use case reads everything again under the user's lock."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def candidates(self, now: datetime) -> list[UUID]:
        tried = (
            select(BillingEntryRow.id)
            .where(
                BillingEntryRow.user_id == UserRow.id,
                BillingEntryRow.kind == EntryKind.RENEWAL_NOT_DONE.value,
                BillingEntryRow.plan_until_before == UserRow.plan_until,
            )
            .exists()
        )
        rows = await self._session.execute(
            select(UserRow.id)
            .join(BillingAccountRow, BillingAccountRow.user_id == UserRow.id)
            .where(
                BillingAccountRow.auto_renew.is_(True),
                UserRow.plan != Plan.FREE.value,
                UserRow.plan_until.is_not(None),
                UserRow.plan_until <= now,
                now < UserRow.plan_until + GRACE,
                UserRow.deleted_at.is_(None),
                ~tried,
            )
            .order_by(UserRow.plan_until, UserRow.id)
        )
        return list(rows.scalars())


class SqlAlchemyBillingReader(_Reads):
    async def account(self, user_id: UUID) -> BillingAccount:
        row = (
            await self._session.execute(
                select(BillingAccountRow).where(BillingAccountRow.user_id == user_id)
            )
        ).scalar_one_or_none()
        return _account(row) if row is not None else BillingAccount.empty()

    async def standing(self, user_id: UUID) -> Standing:
        plan, until = (
            await self._session.execute(
                select(UserRow.plan, UserRow.plan_until).where(UserRow.id == user_id)
            )
        ).one()
        return Standing(Plan(plan), until)

    async def deposit_addresses(self, user_id: UUID) -> list[AssignedAddress]:
        rows = (
            await self._session.execute(
                select(DepositAddressRow)
                .where(DepositAddressRow.user_id == user_id)
                .order_by(DepositAddressRow.network)
            )
        ).scalars()
        return [assigned(row) for row in rows]

    async def entries(self, user_id: UUID, limit: int) -> list[Entry]:
        rows = (
            await self._session.execute(
                select(BillingEntryRow)
                .where(BillingEntryRow.user_id == user_id)
                .order_by(BillingEntryRow.seq.desc())
                .limit(limit)
            )
        ).scalars()
        return [_entry(row) for row in rows]
