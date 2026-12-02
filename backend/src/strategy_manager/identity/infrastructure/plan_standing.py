"""``SqlAlchemyPlanStanding``: what a user's plan keeps active (paid-plans S3, S4, PP.3b).

"Out of plan" is computed, never stored. An author's active strategies (enabled, not
archived), and a user's active subscriptions to strategies other users author, are each
ranked by creation, oldest first, the id breaking a tie; the ones past the limit of the
plan in force are out of plan (S6: on Free, the two oldest of each stay). The author's own
subscription, through which they trade their strategy, never counts. The admin has no
limit.

Every read here is plain, never a row lock: the strategy's policy is read before the
pool's advisory lock too, and a row lock there would invert the order (pool lock first,
row locks after). A caller that needs the count to hold until it commits (the door,
enabling a strategy or subscribing) locks the user's row itself.
"""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.domain.plan import Plan, PlanLimits, effective_plan
from strategy_manager.identity.domain.user import InvalidEmailError, normalize_email
from strategy_manager.shared.application.ports import ClockPort

_ACTIVE_STRATEGY = "s.enabled AND s.archived_at IS NULL"

# A subscription to a strategy someone else authors, still opening positions.
_ACTIVE_SUBSCRIPTION_TO_OTHERS = "sub.status = 'ACTIVE' AND s.author_id <> sub.user_id"


class SqlAlchemyPlanStanding:
    def __init__(
        self,
        session: AsyncSession,
        limits: Mapping[Plan, PlanLimits],
        admin_email: str,
        clock: ClockPort,
    ) -> None:
        self._session = session
        self._limits = limits
        self._clock = clock
        try:
            self._admin_email: str | None = normalize_email(admin_email)
        except InvalidEmailError:
            # No admin configured: nobody is unlimited.
            self._admin_email = None

    async def limits_of(self, user_id: UUID) -> PlanLimits | None:
        """The limits of the plan in force for ``user_id``; ``None`` for the admin, who
        has no limit. A user with no row raises: reading one as unlimited, or as Free,
        would decide on a fact the database does not hold."""
        row = (
            await self._session.execute(
                text("SELECT email, plan, plan_until FROM users WHERE id = :id"),
                {"id": user_id},
            )
        ).one_or_none()
        if row is None:
            raise LookupError(f"user {str(user_id)[:8]} has no row; their plan is unknown")
        email, plan, until = row
        if self._admin_email is not None and email == self._admin_email:
            return None
        return self._limits[effective_plan(Plan(plan), until, self._clock.now())]

    async def active_strategies(self, author_id: UUID) -> int:
        return int(
            (
                await self._session.execute(
                    text(
                        "SELECT count(*) FROM strategies s "
                        f"WHERE s.author_id = :id AND {_ACTIVE_STRATEGY}"
                    ),
                    {"id": author_id},
                )
            ).scalar_one()
        )

    async def active_subscriptions_to_others(self, user_id: UUID) -> int:
        return int(
            (
                await self._session.execute(
                    text(
                        "SELECT count(*) FROM subscriptions sub "
                        "JOIN strategies s ON s.id = sub.strategy_id "
                        f"WHERE sub.user_id = :id AND {_ACTIVE_SUBSCRIPTION_TO_OTHERS}"
                    ),
                    {"id": user_id},
                )
            ).scalar_one()
        )

    async def strategy_out_of_plan(self, strategy_id: UUID) -> bool:
        """Whether ``strategy_id`` is active and ranks past its author's limit. A strategy
        that is not active is not this rule's to refuse."""
        row = (
            await self._session.execute(
                text(
                    "SELECT t.author_id, ("
                    "  SELECT count(*) FROM strategies s"
                    f"  WHERE s.author_id = t.author_id AND {_ACTIVE_STRATEGY}"
                    "    AND (s.created_at, s.id) < (t.created_at, t.id)"
                    ") FROM strategies t "
                    f"WHERE t.id = :id AND t.enabled AND t.archived_at IS NULL"
                ),
                {"id": strategy_id},
            )
        ).one_or_none()
        if row is None:
            return False
        author_id, older = row
        limits = await self.limits_of(author_id)
        return limits is not None and older >= limits.strategies

    async def subscription_out_of_plan(self, subscription_id: UUID) -> bool:
        """Whether ``subscription_id`` is an active subscription to another author's
        strategy that ranks past its user's limit. The author's own subscription, and one
        leaving or ended, are not this rule's to refuse."""
        row = (
            await self._session.execute(
                text(
                    "SELECT t.user_id, ("
                    "  SELECT count(*) FROM subscriptions sub"
                    "  JOIN strategies s ON s.id = sub.strategy_id"
                    f"  WHERE sub.user_id = t.user_id AND {_ACTIVE_SUBSCRIPTION_TO_OTHERS}"
                    "    AND (sub.created_at, sub.id) < (t.created_at, t.id)"
                    ") FROM subscriptions t JOIN strategies ts ON ts.id = t.strategy_id "
                    "WHERE t.id = :id AND t.status = 'ACTIVE' AND ts.author_id <> t.user_id"
                ),
                {"id": subscription_id},
            )
        ).one_or_none()
        if row is None:
            return False
        user_id, older = row
        limits = await self.limits_of(user_id)
        return limits is not None and older >= limits.subscriptions
