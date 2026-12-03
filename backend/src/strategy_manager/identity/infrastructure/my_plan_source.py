"""``SqlAlchemyMyPlanSource``: what ``/me/plan`` reads and the choice it writes
(paid-plans PP.4, D9; migration 0056).

"Active" is ``plan_standing``'s own definition, so what the user is shown is what the
limits count. Open positions use the mode guard's one definition of an open allocation,
then trace each to the strategy and the subscription it went through. The writes are
statements on the caller's session: the route's transaction commits them.
"""

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.execution.infrastructure.mode_origin_reader import (
    SqlAlchemyModeOriginReader,
)
from strategy_manager.identity.application.my_plan import (
    ActiveStrategy,
    ActiveSubscription,
    OpenPositions,
    SavedChoice,
    StoredPlan,
)
from strategy_manager.identity.domain.plan import Plan
from strategy_manager.identity.infrastructure import plan_choice_models  # noqa: F401
from strategy_manager.identity.infrastructure.plan_standing import (
    _ACTIVE_STRATEGY,
    _ACTIVE_SUBSCRIPTION_TO_OTHERS,
)


class SqlAlchemyMyPlanSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def stored_plan(self, user_id: UUID) -> StoredPlan:
        row = (
            await self._session.execute(
                text("SELECT plan, plan_until FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one_or_none()
        if row is None:
            raise LookupError(f"user {str(user_id)[:8]} has no row; their plan is unknown")
        return StoredPlan(plan=Plan(row[0]), plan_until=row[1])

    async def active_strategies(self, user_id: UUID) -> Sequence[ActiveStrategy]:
        rows = await self._session.execute(
            text(
                "SELECT s.id, s.name, s.created_at FROM strategies s "
                f"WHERE s.author_id = :id AND {_ACTIVE_STRATEGY} "
                "ORDER BY s.created_at, s.id"
            ),
            {"id": user_id},
        )
        return [ActiveStrategy(id=id_, name=name, since=since) for id_, name, since in rows]

    async def active_subscriptions(self, user_id: UUID) -> Sequence[ActiveSubscription]:
        rows = await self._session.execute(
            text(
                "SELECT sub.id, s.name, a.display_name, sub.created_at "
                "FROM subscriptions sub "
                "JOIN strategies s ON s.id = sub.strategy_id "
                "JOIN users a ON a.id = s.author_id "
                f"WHERE sub.user_id = :id AND {_ACTIVE_SUBSCRIPTION_TO_OTHERS} "
                "ORDER BY sub.created_at, sub.id"
            ),
            {"id": user_id},
        )
        return [
            ActiveSubscription(id=id_, strategy_name=name, author_name=author, since=since)
            for id_, name, author, since in rows
        ]

    async def open_positions(self, user_id: UUID) -> OpenPositions:
        open_ids = [
            each.allocation_id
            for each in await SqlAlchemyModeOriginReader(self._session).open_allocations(user_id)
        ]
        if not open_ids:
            return OpenPositions(by_strategy={}, by_subscription={})
        rows = await self._session.execute(
            text(
                "SELECT r.strategy_id, d.subscription_id FROM reservations r "
                "JOIN signal_deliveries d ON d.id = r.delivery_id "
                "WHERE r.user_id = :user AND r.id = ANY(:ids)"
            ),
            {"user": user_id, "ids": open_ids},
        )
        by_strategy: Counter[UUID] = Counter()
        by_subscription: Counter[UUID] = Counter()
        for strategy_id, subscription_id in rows:
            by_strategy[strategy_id] += 1
            by_subscription[subscription_id] += 1
        return OpenPositions(by_strategy=by_strategy, by_subscription=by_subscription)

    async def saved_choice(self, user_id: UUID, plan_until: datetime) -> SavedChoice | None:
        made = (
            await self._session.execute(
                text("SELECT 1 FROM plan_choices WHERE user_id = :id AND plan_until = :until"),
                {"id": user_id, "until": plan_until},
            )
        ).one_or_none()
        if made is None:
            return None
        rows = await self._session.execute(
            text(
                "SELECT strategy_id, subscription_id FROM plan_choice_items "
                "WHERE user_id = :id AND kept"
            ),
            {"id": user_id},
        )
        strategies: set[UUID] = set()
        subscriptions: set[UUID] = set()
        for strategy_id, subscription_id in rows:
            if strategy_id is not None:
                strategies.add(strategy_id)
            if subscription_id is not None:
                subscriptions.add(subscription_id)
        return SavedChoice(frozenset(strategies), frozenset(subscriptions))

    async def lock_user(self, user_id: UUID) -> None:
        await self._session.execute(
            text("SELECT 1 FROM users WHERE id = :id FOR UPDATE"), {"id": user_id}
        )

    async def save_choice(
        self,
        user_id: UUID,
        *,
        plan_until: datetime,
        chosen_at: datetime,
        strategies: Sequence[UUID],
        subscriptions: Sequence[UUID],
    ) -> None:
        # The items go with the choice (ON DELETE CASCADE): a replace, never a merge.
        await self._session.execute(
            text("DELETE FROM plan_choices WHERE user_id = :id"), {"id": user_id}
        )
        await self._session.execute(
            text(
                "INSERT INTO plan_choices (user_id, plan_until, chosen_at) "
                "VALUES (:id, :until, :at)"
            ),
            {"id": user_id, "until": plan_until, "at": chosen_at},
        )
        for strategy_id in strategies:
            await self._session.execute(
                text(
                    "INSERT INTO plan_choice_items (id, user_id, strategy_id) "
                    "VALUES (:item, :id, :target)"
                ),
                {"item": uuid4(), "id": user_id, "target": strategy_id},
            )
        for subscription_id in subscriptions:
            await self._session.execute(
                text(
                    "INSERT INTO plan_choice_items (id, user_id, subscription_id) "
                    "VALUES (:item, :id, :target)"
                ),
                {"item": uuid4(), "id": user_id, "target": subscription_id},
            )
        # What is active and the choice does not keep is stored as left out: once the grace
        # is over it stops opening even with room under the limit, and it holds no place
        # there (D11). Under the user's row lock, so "active" is what the choice was made on.
        await self._session.execute(
            text(
                "INSERT INTO plan_choice_items (id, user_id, strategy_id, kept) "
                "SELECT gen_random_uuid(), :id, s.id, false FROM strategies s "
                f"WHERE s.author_id = :id AND {_ACTIVE_STRATEGY} "
                "AND NOT (s.id = ANY(:kept))"
            ),
            {"id": user_id, "kept": list(strategies)},
        )
        await self._session.execute(
            text(
                "INSERT INTO plan_choice_items (id, user_id, subscription_id, kept) "
                "SELECT gen_random_uuid(), :id, sub.id, false FROM subscriptions sub "
                "JOIN strategies s ON s.id = sub.strategy_id "
                f"WHERE sub.user_id = :id AND {_ACTIVE_SUBSCRIPTION_TO_OTHERS} "
                "AND NOT (sub.id = ANY(:kept))"
            ),
            {"id": user_id, "kept": list(subscriptions)},
        )
