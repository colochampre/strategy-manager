"""``SqlAlchemyPlanDoor``: the door of the plan limits (paid-plans S3, S4, PP.3b).

Enabling a strategy and subscribing to another author's each count what the user
already has active and refuse past the limit of their plan. A count alone is a race: two
requests at the limit both read "one below", both write, and the user ends one over. So
the door locks the user's row ``FOR UPDATE`` first and counts after, in the caller's
transaction, and the second request waits for the first to commit and then counts it.

**Lock order.** The pool advisory lock first, then row locks. An opening holds its pool
lock and the author's or subscriber's user row ``FOR SHARE``, so this lock, taken on the
same row, waits for an opening in flight and the opening waits for this transaction; no
cycle, because neither side then asks for the other's pool lock. The user row comes
before the strategy row and the subscription rows, as ``SuspendAccount`` takes them.
Callers therefore lock the user BEFORE any strategy row.

The counts are ``SqlAlchemyPlanStanding``'s, so the door and the signal path read one
definition of "active".
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.infrastructure.plan_standing import SqlAlchemyPlanStanding


class SqlAlchemyPlanDoor:
    def __init__(self, session: AsyncSession, standing: SqlAlchemyPlanStanding) -> None:
        self._session = session
        self._standing = standing

    async def lock_user(self, user_id: UUID) -> None:
        """The user's row ``FOR UPDATE``, held until the caller's transaction ends."""
        await self._session.execute(
            text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": user_id}
        )

    async def strategies_at_limit(self, user_id: UUID) -> int | None:
        """The plan's limit on active strategies when ``user_id`` already has that many;
        ``None`` when there is room, and for the admin, who has no limit."""
        limits = await self._standing.limits_of(user_id)
        if limits is None:
            return None
        if await self._standing.active_strategies(user_id) >= limits.strategies:
            return limits.strategies
        return None

    async def subscriptions_at_limit(self, user_id: UUID) -> int | None:
        """The plan's limit on subscriptions to other authors' strategies when ``user_id``
        already has that many; ``None`` when there is room, and for the admin."""
        limits = await self._standing.limits_of(user_id)
        if limits is None:
            return None
        if await self._standing.active_subscriptions_to_others(user_id) >= limits.subscriptions:
            return limits.subscriptions
        return None
