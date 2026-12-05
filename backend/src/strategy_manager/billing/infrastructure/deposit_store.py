"""``DepositAddressStore`` over ``deposit_addresses`` (migration ``0058``, paid-plans PP.5b).

The per-network advisory lock is the single-argument ``pg_advisory_xact_lock(hashtext(...))``
form ``recurring_jobs`` uses: it never collides with the two-argument pool locks of the
allocation engine, and it is not the ``billing_accounts`` lock, so assigning an address never
waits on a user's purchase.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.billing.domain.deposit import AssignedAddress, Network
from strategy_manager.billing.infrastructure.models import DepositAddressRow
from strategy_manager.identity.infrastructure.models import UserRow


def lock_name(network: Network) -> str:
    return f"deposit_addresses:{network.value}"


def assigned(row: DepositAddressRow) -> AssignedAddress:
    return AssignedAddress(Network(row.network), row.address, row.index)


class SqlAlchemyDepositAddressStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def user_exists(self, user_id: UUID) -> bool:
        found = (
            await self._session.execute(
                select(UserRow.id).where(UserRow.id == user_id, UserRow.deleted_at.is_(None))
            )
        ).first()
        return found is not None

    async def address_of(self, user_id: UUID, network: Network) -> AssignedAddress | None:
        row = (
            await self._session.execute(
                select(DepositAddressRow)
                .where(
                    DepositAddressRow.user_id == user_id,
                    DepositAddressRow.network == network.value,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        return assigned(row) if row is not None else None

    async def lock_network(self, network: Network) -> None:
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:name)::bigint)"),
            {"name": lock_name(network)},
        )

    async def next_index(self, network: Network) -> int:
        highest = (
            await self._session.execute(
                select(func.max(DepositAddressRow.index)).where(
                    DepositAddressRow.network == network.value
                )
            )
        ).scalar_one()
        return 0 if highest is None else int(highest) + 1

    async def add(self, user_id: UUID, address: AssignedAddress, now: datetime) -> None:
        await self._session.execute(
            insert(DepositAddressRow).values(
                id=uuid4(),
                user_id=user_id,
                network=address.network.value,
                index=address.index,
                address=address.address,
                created_at=now,
            )
        )
