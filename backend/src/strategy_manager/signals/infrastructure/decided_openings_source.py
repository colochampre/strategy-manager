"""``SqlAlchemyDecidedOpenings``: the deliveries that ran an opening and were decided,
counted for one user's pool (skipped-openings SO.2, owner approval L6).

A delivery reaches its pool through its subscription (``subscriptions.pool_id``). It
counts when ``opens`` is set (migration ``0052``) and it is PROCESSED or REJECTED; one
still ACCEPTED or PROCESSING has no outcome yet. The mode is not filtered: a refused
delivery records none, so the two are counted together by design.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.accounts.infrastructure.models import CapitalPoolRow
from strategy_manager.allocation.domain.pool_key import PoolKey
from strategy_manager.signals.application.read_skipped_openings import DecidedOpenings
from strategy_manager.signals.infrastructure.models import SignalDeliveryRow
from strategy_manager.subscriptions.infrastructure.models import SubscriptionRow

_PROCESSED = "PROCESSED"
_REJECTED = "REJECTED"


class SqlAlchemyDecidedOpenings:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def decided(self, user_id: UUID, pool: PoolKey) -> DecidedOpenings:
        rows = (
            await self._session.execute(
                select(
                    SignalDeliveryRow.status,
                    SignalDeliveryRow.outcome_reason,
                    func.count(),
                )
                .join(SubscriptionRow, SubscriptionRow.id == SignalDeliveryRow.subscription_id)
                .join(CapitalPoolRow, CapitalPoolRow.id == SubscriptionRow.pool_id)
                .where(
                    SignalDeliveryRow.user_id == user_id,
                    SignalDeliveryRow.opens.is_(True),
                    SignalDeliveryRow.status.in_((_PROCESSED, _REJECTED)),
                    CapitalPoolRow.user_id == user_id,
                    CapitalPoolRow.exchange == pool.exchange.value,
                    CapitalPoolRow.venue == pool.venue.value,
                    CapitalPoolRow.settlement_currency == pool.settlement_currency.value,
                )
                .group_by(SignalDeliveryRow.status, SignalDeliveryRow.outcome_reason)
            )
        ).all()
        processed = 0
        rejected: dict[str | None, int] = {}
        for status, reason, count in rows:
            if status == _PROCESSED:
                processed += count
            else:
                rejected[reason] = rejected.get(reason, 0) + count
        return DecidedOpenings(processed=processed, rejected_by_reason=rejected)
