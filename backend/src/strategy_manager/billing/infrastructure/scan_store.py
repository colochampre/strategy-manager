"""``DepositScanStore`` over ``deposit_addresses`` and ``deposit_scan_cursors`` (migration
``0059``, paid-plans PP.5c).

The scan reads the stored addresses rather than deriving them (D21), and takes no lock: a
cursor only moves forward, by one statement, and a credit takes the user's own lock itself.
"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.billing.application.scan_deposits import GivenAddress
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.infrastructure.models import DepositAddressRow, DepositScanCursorRow


class SqlAlchemyDepositScanStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def addresses(self, network: Network) -> dict[str, GivenAddress]:
        rows = await self._session.execute(
            select(
                DepositAddressRow.address, DepositAddressRow.user_id, DepositAddressRow.created_at
            ).where(DepositAddressRow.network == network.value)
        )
        return {
            address: GivenAddress(user_id, given_at) for address, user_id, given_at in rows.all()
        }

    async def cursor(self, network: Network) -> int | None:
        block = (
            await self._session.execute(
                select(DepositScanCursorRow.last_block).where(
                    DepositScanCursorRow.network == network.value
                )
            )
        ).scalar_one_or_none()
        return None if block is None else int(block)

    async def save_cursor(self, network: Network, block: int, now: datetime) -> None:
        insert = pg_insert(DepositScanCursorRow).values(
            network=network.value, last_block=block, updated_at=now
        )
        await self._session.execute(
            insert.on_conflict_do_update(
                index_elements=[DepositScanCursorRow.network],
                set_={
                    "last_block": func.greatest(DepositScanCursorRow.last_block, block),
                    "updated_at": now,
                },
            )
        )
