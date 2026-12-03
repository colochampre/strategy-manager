"""The plan of the signed-in user, and the choice of what stays active when it lapses
(openspec/changes/paid-plans, PP.4, S4-S6, D9).

``ReadMyPlan`` tells the plan in force (the grace counts), when the grace ends and, only
during it, what is active and what would stay. What would stay is the saved choice while
it is valid for the plan date the user holds, else the oldest up to the limit of the plan
it falls back to (S6). ``ChooseWhatStays`` saves the choice: only during the grace, only
among what is active, never past the limits of the plan it falls back to. The admin has
no limit, so nothing lapses for them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from strategy_manager.identity.application.ports import CommitPort
from strategy_manager.identity.domain.plan import Plan, PlanLimits, effective_plan, grace_until
from strategy_manager.shared.application.ports import ClockPort


@dataclass(frozen=True, slots=True)
class StoredPlan:
    plan: Plan
    plan_until: datetime | None


@dataclass(frozen=True, slots=True)
class ActiveStrategy:
    id: UUID
    name: str
    since: datetime


@dataclass(frozen=True, slots=True)
class ActiveSubscription:
    id: UUID
    strategy_name: str
    author_name: str | None
    since: datetime


@dataclass(frozen=True, slots=True)
class OpenPositions:
    """The user's open allocations, counted by the strategy and by the subscription they
    went through."""

    by_strategy: Mapping[UUID, int]
    by_subscription: Mapping[UUID, int]


@dataclass(frozen=True, slots=True)
class SavedChoice:
    strategies: frozenset[UUID]
    subscriptions: frozenset[UUID]


class MyPlanSourcePort(Protocol):
    async def stored_plan(self, user_id: UUID) -> StoredPlan: ...

    async def active_strategies(self, user_id: UUID) -> Sequence[ActiveStrategy]:
        """Oldest first, the id breaking a tie."""
        ...

    async def active_subscriptions(self, user_id: UUID) -> Sequence[ActiveSubscription]:
        """To other authors' strategies, oldest first, the id breaking a tie."""
        ...

    async def open_positions(self, user_id: UUID) -> OpenPositions: ...

    async def saved_choice(self, user_id: UUID, plan_until: datetime) -> SavedChoice | None:
        """The choice made for exactly ``plan_until``, or ``None``."""
        ...

    async def lock_user(self, user_id: UUID) -> None:
        """Serializes the choice with a change of the user's plan."""
        ...

    async def save_choice(
        self,
        user_id: UUID,
        *,
        plan_until: datetime,
        chosen_at: datetime,
        strategies: Sequence[UUID],
        subscriptions: Sequence[UUID],
    ) -> None:
        """Replaces any previous choice."""
        ...


@dataclass(frozen=True, slots=True)
class FallsBackTo:
    plan: Plan
    strategies: int
    subscriptions: int


@dataclass(frozen=True, slots=True)
class PlanStrategy:
    id: UUID
    name: str
    since: datetime
    open_positions: int
    kept: bool


@dataclass(frozen=True, slots=True)
class PlanSubscription:
    id: UUID
    strategy_name: str
    author_name: str | None
    since: datetime
    open_positions: int
    kept: bool


@dataclass(frozen=True, slots=True)
class MyPlan:
    plan: Plan
    plan_until: datetime | None
    grace_until: datetime | None
    unlimited: bool
    falls_back_to: FallsBackTo | None
    active_strategies: int
    active_subscriptions: int
    choice_made: bool
    strategies: tuple[PlanStrategy, ...]
    subscriptions: tuple[PlanSubscription, ...]


class ReadMyPlan:
    def __init__(
        self,
        source: MyPlanSourcePort,
        limits: Mapping[Plan, PlanLimits],
        clock: ClockPort,
    ) -> None:
        self._source = source
        self._limits = limits
        self._clock = clock

    async def read(self, user_id: UUID, *, unlimited: bool) -> MyPlan:
        stored = await self._source.stored_plan(user_id)
        now = self._clock.now()
        strategies = await self._source.active_strategies(user_id)
        subscriptions = await self._source.active_subscriptions(user_id)
        grace = (
            None if unlimited else grace_until(stored.plan, stored.plan_until, now)
        )
        plan = effective_plan(stored.plan, stored.plan_until, now)
        if grace is None or stored.plan_until is None:
            return MyPlan(
                plan=plan,
                plan_until=stored.plan_until,
                grace_until=None,
                unlimited=unlimited,
                falls_back_to=None,
                active_strategies=len(strategies),
                active_subscriptions=len(subscriptions),
                choice_made=await self._choice_made(user_id, stored),
                strategies=(),
                subscriptions=(),
            )
        fallback = self._limits[Plan.FREE]
        choice = await self._source.saved_choice(user_id, stored.plan_until)
        positions = await self._source.open_positions(user_id)
        return MyPlan(
            plan=plan,
            plan_until=stored.plan_until,
            grace_until=grace,
            unlimited=False,
            falls_back_to=FallsBackTo(Plan.FREE, fallback.strategies, fallback.subscriptions),
            active_strategies=len(strategies),
            active_subscriptions=len(subscriptions),
            choice_made=choice is not None,
            strategies=tuple(
                PlanStrategy(
                    id=each.id,
                    name=each.name,
                    since=each.since,
                    open_positions=positions.by_strategy.get(each.id, 0),
                    kept=(
                        each.id in choice.strategies
                        if choice is not None
                        else index < fallback.strategies
                    ),
                )
                for index, each in enumerate(strategies)
            ),
            subscriptions=tuple(
                PlanSubscription(
                    id=each.id,
                    strategy_name=each.strategy_name,
                    author_name=each.author_name,
                    since=each.since,
                    open_positions=positions.by_subscription.get(each.id, 0),
                    kept=(
                        each.id in choice.subscriptions
                        if choice is not None
                        else index < fallback.subscriptions
                    ),
                )
                for index, each in enumerate(subscriptions)
            ),
        )

    async def _choice_made(self, user_id: UUID, stored: StoredPlan) -> bool:
        if stored.plan_until is None:
            return False
        return await self._source.saved_choice(user_id, stored.plan_until) is not None


class ChoiceRefusal(StrEnum):
    NOT_IN_GRACE = "NOT_IN_GRACE"
    CHOICE_NOT_ACTIVE = "CHOICE_NOT_ACTIVE"
    CHOICE_OVER_THE_LIMIT = "CHOICE_OVER_THE_LIMIT"


class ChoiceRefusedError(Exception):
    def __init__(self, refusal: ChoiceRefusal) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal


class ChooseWhatStays:
    def __init__(
        self,
        source: MyPlanSourcePort,
        limits: Mapping[Plan, PlanLimits],
        clock: ClockPort,
        commit: CommitPort,
    ) -> None:
        self._source = source
        self._limits = limits
        self._clock = clock
        self._commit = commit

    async def execute(
        self,
        user_id: UUID,
        *,
        unlimited: bool,
        strategies: Sequence[UUID],
        subscriptions: Sequence[UUID],
    ) -> None:
        await self._source.lock_user(user_id)
        stored = await self._source.stored_plan(user_id)
        now = self._clock.now()
        if (
            unlimited
            or stored.plan_until is None
            or grace_until(stored.plan, stored.plan_until, now) is None
        ):
            raise ChoiceRefusedError(ChoiceRefusal.NOT_IN_GRACE)
        chosen_strategies = tuple(dict.fromkeys(strategies))
        chosen_subscriptions = tuple(dict.fromkeys(subscriptions))
        active_strategies = {each.id for each in await self._source.active_strategies(user_id)}
        active_subscriptions = {
            each.id for each in await self._source.active_subscriptions(user_id)
        }
        if not set(chosen_strategies) <= active_strategies or not set(
            chosen_subscriptions
        ) <= active_subscriptions:
            raise ChoiceRefusedError(ChoiceRefusal.CHOICE_NOT_ACTIVE)
        fallback = self._limits[Plan.FREE]
        if (
            len(chosen_strategies) > fallback.strategies
            or len(chosen_subscriptions) > fallback.subscriptions
        ):
            raise ChoiceRefusedError(ChoiceRefusal.CHOICE_OVER_THE_LIMIT)
        await self._source.save_choice(
            user_id,
            plan_until=stored.plan_until,
            chosen_at=now,
            strategies=chosen_strategies,
            subscriptions=chosen_subscriptions,
        )
        await self._commit.commit()
