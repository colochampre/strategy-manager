"""The real ``StrategySubscribersAdapter`` on a session, for the integration tests
that build ``ArchiveStrategy`` and ``DeleteStrategy`` by hand."""

from typing import TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.allocation.infrastructure.repository import (
    SqlAlchemyReservationRepository,
)
from strategy_manager.execution.infrastructure.repository import (
    SqlAlchemyExecutionAttemptRepository,
)
from strategy_manager.identity.infrastructure.plan_door_lock import SqlAlchemyPlanDoor
from strategy_manager.identity.infrastructure.plan_limits import plan_limits
from strategy_manager.identity.infrastructure.plan_standing import SqlAlchemyPlanStanding
from strategy_manager.ledger.application.read_symbol_holdings import ReadSymbolHoldings
from strategy_manager.ledger.infrastructure.repository import SqlAlchemyLedgerRepository
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.strategies.infrastructure.exposure_adapter import StrategyExposureAdapter
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter
from strategy_manager.strategies.infrastructure.subscribers_adapter import (
    StrategySubscribersAdapter,
)


class RealDisableGuard(TypedDict):
    """The keyword arguments ``UpdateStrategy`` takes for the disable guard, real."""

    pool_lock: PoolLockAdapter
    subscribers: StrategySubscribersAdapter
    exposure: StrategyExposureAdapter
    plan_door: SqlAlchemyPlanDoor


def real_plan_door(session: AsyncSession) -> SqlAlchemyPlanDoor:
    """The real plan door, on the settings' limits and the system clock."""
    settings = get_settings()
    return SqlAlchemyPlanDoor(
        session,
        SqlAlchemyPlanStanding(session, plan_limits(settings), settings.admin_email, SystemClock()),
    )


def real_disable_guard(session: AsyncSession) -> RealDisableGuard:
    ledger = SqlAlchemyLedgerRepository(session)
    return {
        "plan_door": real_plan_door(session),
        "pool_lock": PoolLockAdapter(session),
        "subscribers": real_subscribers(session),
        "exposure": StrategyExposureAdapter(
            ledger=ledger,
            symbol_holdings=ReadSymbolHoldings(ledger),
            reservations=SqlAlchemyReservationRepository(session),
            attempts=SqlAlchemyExecutionAttemptRepository(session),
        ),
    }


def real_subscribers(session: AsyncSession) -> StrategySubscribersAdapter:
    ledger = SqlAlchemyLedgerRepository(session)
    return StrategySubscribersAdapter(session, ledger, ReadSymbolHoldings(ledger))
