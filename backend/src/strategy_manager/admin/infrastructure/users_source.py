"""``SqlAlchemyUsersSource``: implements ``UsersSourcePort`` over the readers each
fact already has, so the list cannot drift from them. ``read_key_coverage`` is the
worker's own degraded sweep, and ``open_allocations`` is the mode guard's and the
open-positions panel's one definition of "open".
"""

from collections.abc import Mapping, Sequence
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.accounts.infrastructure.key_coverage import read_key_coverage
from strategy_manager.admin.application.ports import ExchangeCoverage, SeatHolder, SeatSurvey
from strategy_manager.execution.infrastructure.mode_origin_reader import (
    SqlAlchemyModeOriginReader,
)
from strategy_manager.identity.domain.access_seats import SeatLostReason, UserSeat
from strategy_manager.identity.domain.plan import Plan
from strategy_manager.identity.domain.user import User
from strategy_manager.identity.infrastructure.user_repository import SqlAlchemyUserRepository
from strategy_manager.subscriptions.infrastructure.repository import (
    SqlAlchemySubscriptionRepository,
)


class SqlAlchemyUsersSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def users(self) -> Sequence[User]:
        return await SqlAlchemyUserRepository(self._session).everyone()

    async def coverage(self) -> ExchangeCoverage:
        coverage = await read_key_coverage(self._session)
        return ExchangeCoverage(enabled_pools=coverage.configured, active_keys=coverage.active)

    async def live_subscriptions(self) -> Mapping[UUID, int]:
        return await SqlAlchemySubscriptionRepository(self._session).live_counts_by_user()

    async def open_allocation_owners(self) -> Sequence[UUID]:
        allocations = await SqlAlchemyModeOriginReader(self._session).open_allocations()
        return [allocation.user_id for allocation in allocations]

    async def seats(self) -> Mapping[UUID, UserSeat]:
        rows = await self._session.execute(
            text("SELECT user_id, held, lost_at, lost_reason FROM user_seats")
        )
        return {
            user_id: UserSeat(
                held=held,
                lost_at=lost_at,
                lost_reason=None if reason is None else SeatLostReason(reason),
            )
            for user_id, held, lost_at, reason in rows
        }


class SqlAlchemySeatSurveySource:
    """What the margin job stored (migration 0055), for the strip over ``/users``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def survey(self) -> SeatSurvey | None:
        row = (
            await self._session.execute(text("SELECT observed_at, held FROM seat_surveys"))
        ).one_or_none()
        return None if row is None else SeatSurvey(observed_at=row[0], held=row[1])

    async def holders(self) -> Sequence[SeatHolder]:
        rows = await self._session.execute(
            text(
                "SELECT u.email, u.plan, u.plan_until FROM user_seats s "
                "JOIN users u ON u.id = s.user_id WHERE s.held AND u.deleted_at IS NULL"
            )
        )
        return [
            SeatHolder(email=email, plan=Plan(plan), plan_until=until)
            for email, plan, until in rows
        ]

    async def users_without_seat(self) -> int:
        return int(
            (
                await self._session.execute(
                    text(
                        "SELECT count(*) FROM user_seats s JOIN users u ON u.id = s.user_id "
                        "WHERE NOT s.held AND u.deleted_at IS NULL"
                    )
                )
            ).scalar_one()
        )
