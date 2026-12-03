"""``SqlAlchemyPlanStanding``: what a user's plan keeps active (paid-plans S3, S4, PP.3b).

"Out of plan" is computed, never stored. An author's active strategies (enabled, not
archived), and a user's active subscriptions to strategies other users author, are each
ranked by a saved choice first (PP.4: what it keeps, while the choice is valid for the
plan date the user holds), then by creation, oldest first, the id breaking a tie; the ones
past the limit of the plan in force are out of plan (S6: on Free, the two oldest of each
stay). Once the grace is over, what a valid choice left out is out of plan too, even with
room under the limit, and holds no place in the ranking (D11). The author's own
subscription, through which they trade their strategy, never counts. The admin has no limit.

Every read here is plain, never a row lock: the strategy's policy is read before the
pool's advisory lock too, and a row lock there would invert the order (pool lock first,
row locks after). A caller that needs the count to hold until it commits (the door,
enabling a strategy or subscribing) locks the user's row itself.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.domain.plan import GRACE, Plan, PlanLimits, effective_plan
from strategy_manager.identity.domain.user import InvalidEmailError, normalize_email
from strategy_manager.identity.infrastructure import plan_choice_models  # noqa: F401
from strategy_manager.shared.application.ports import ClockPort

_ACTIVE_STRATEGY = "s.enabled AND s.archived_at IS NULL"

# A subscription to a strategy someone else authors, still opening positions.
_ACTIVE_SUBSCRIPTION_TO_OTHERS = "sub.status = 'ACTIVE' AND s.author_id <> sub.user_id"


# The rank of a row a valid choice left out, once the grace is over: out of plan.
_LEFT_OUT = 2


def _chosen(item_column: str, owner_column: str, alias: str) -> str:
    """The first part of the ranking key: 0 when a saved choice still valid keeps the row,
    ``_LEFT_OUT`` when it left the row out and the grace is over (``:lapsed_before`` is now
    less the grace), else 1. A choice is valid while it was made for the plan date the user
    holds now, so a renewal (a new date) or a move to Free (no date) leaves it unused; with
    no valid choice every row is 1 and the ranking is by age alone (PP.4, D9, D11)."""
    item = (
        "SELECT 1 FROM plan_choice_items i "
        "JOIN plan_choices c ON c.user_id = i.user_id "
        "JOIN users cu ON cu.id = c.user_id AND cu.plan_until = c.plan_until "
        f"WHERE i.{item_column} = {alias}.id AND i.user_id = {alias}.{owner_column}"
    )
    return (
        f"(CASE WHEN EXISTS ({item} AND i.kept) THEN 0 "
        f"WHEN EXISTS ({item} AND NOT i.kept AND cu.plan_until <= :lapsed_before) "
        f"THEN {_LEFT_OUT} ELSE 1 END)"
    )


def _past_the_limit(ranked: Sequence[Any], limit: int) -> frozenset[UUID]:
    """The ids of ``(id, rank)`` rows, in ranking order, past ``limit`` or left out."""
    return frozenset(
        row[0] for index, row in enumerate(ranked) if index >= limit or row[1] == _LEFT_OUT
    )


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

    def _lapsed_before(self) -> datetime:
        """A plan dated at or before this instant has run out of its grace."""
        return self._clock.now() - GRACE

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

    async def strategies_out_of_plan(self, strategy_ids: Sequence[UUID]) -> frozenset[UUID]:
        """The ones among ``strategy_ids`` that are active and rank past their own author's
        limit, each judged by its author's plan. Not active, not this rule's to refuse."""
        if not strategy_ids:
            return frozenset()
        rows = await self._session.execute(
            text(
                "SELECT t.id, t.author_id, ("
                "  SELECT count(*) FROM strategies s"
                f"  WHERE s.author_id = t.author_id AND {_ACTIVE_STRATEGY}"
                f"    AND ({_chosen('strategy_id', 'author_id', 's')}, s.created_at, s.id)"
                f"      < ({_chosen('strategy_id', 'author_id', 't')}, t.created_at, t.id)"
                f"), {_chosen('strategy_id', 'author_id', 't')} FROM strategies t "
                "WHERE t.id = ANY(:ids) AND t.enabled AND t.archived_at IS NULL"
            ),
            {"ids": list(strategy_ids), "lapsed_before": self._lapsed_before()},
        )
        limits_by_author: dict[UUID, PlanLimits | None] = {}
        out: set[UUID] = set()
        for strategy_id, author_id, older, rank in rows.all():
            if author_id not in limits_by_author:
                limits_by_author[author_id] = await self.limits_of(author_id)
            limits = limits_by_author[author_id]
            if limits is not None and (rank == _LEFT_OUT or older >= limits.strategies):
                out.add(strategy_id)
        return frozenset(out)

    async def out_of_plan_strategies(self, author_id: UUID) -> frozenset[UUID]:
        """Every active strategy of ``author_id`` past their limit, in one read: the same
        ranking ``strategy_out_of_plan`` applies to one."""
        limits = await self.limits_of(author_id)
        if limits is None:
            return frozenset()
        rows = await self._session.execute(
            text(
                f"SELECT s.id, {_chosen('strategy_id', 'author_id', 's')} AS rank "
                f"FROM strategies s WHERE s.author_id = :id AND {_ACTIVE_STRATEGY} "
                "ORDER BY rank, s.created_at, s.id"
            ),
            {"id": author_id, "lapsed_before": self._lapsed_before()},
        )
        return _past_the_limit(rows.all(), limits.strategies)

    async def out_of_plan_subscriptions(self, user_id: UUID) -> frozenset[UUID]:
        """Every active subscription to another author's strategy of ``user_id`` past
        their limit, in one read."""
        limits = await self.limits_of(user_id)
        if limits is None:
            return frozenset()
        rows = await self._session.execute(
            text(
                f"SELECT sub.id, {_chosen('subscription_id', 'user_id', 'sub')} AS rank "
                "FROM subscriptions sub "
                "JOIN strategies s ON s.id = sub.strategy_id "
                f"WHERE sub.user_id = :id AND {_ACTIVE_SUBSCRIPTION_TO_OTHERS} "
                "ORDER BY rank, sub.created_at, sub.id"
            ),
            {"id": user_id, "lapsed_before": self._lapsed_before()},
        )
        return _past_the_limit(rows.all(), limits.subscriptions)

    async def strategy_out_of_plan(self, strategy_id: UUID) -> bool:
        """Whether ``strategy_id`` is active and ranks past its author's limit. A strategy
        that is not active is not this rule's to refuse."""
        return strategy_id in await self.strategies_out_of_plan([strategy_id])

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
                    f"    AND ({_chosen('subscription_id', 'user_id', 'sub')}, "
                    "      sub.created_at, sub.id) "
                    f"      < ({_chosen('subscription_id', 'user_id', 't')}, t.created_at, t.id)"
                    f"), {_chosen('subscription_id', 'user_id', 't')} "
                    "FROM subscriptions t JOIN strategies ts ON ts.id = t.strategy_id "
                    "WHERE t.id = :id AND t.status = 'ACTIVE' AND ts.author_id <> t.user_id"
                ),
                {"id": subscription_id, "lapsed_before": self._lapsed_before()},
            )
        ).one_or_none()
        if row is None:
            return False
        user_id, older, rank = row
        limits = await self.limits_of(user_id)
        return limits is not None and (rank == _LEFT_OUT or older >= limits.subscriptions)
