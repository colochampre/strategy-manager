"""``ReadUsers``: every user with their state (tasks.md F.7, decision 8)."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from strategy_manager.admin.application.ports import UserExchange, UsersSourcePort
from strategy_manager.identity.domain.access_seats import UserSeat
from strategy_manager.identity.domain.plan import Plan, effective_plan, grace_until
from strategy_manager.identity.domain.profile import Profile
from strategy_manager.shared.domain.mode import Mode


@dataclass(frozen=True, slots=True)
class UserState:
    id: UUID
    email: str
    display_name: str | None
    mode: Mode
    exchanges_with_key: tuple[str, ...]
    exchanges_with_no_key: tuple[str, ...]
    subscriptions: int
    open_positions: int
    last_seen_at: datetime
    #: What the sign-up form gave (public-site LS3), or ``None`` before it.
    identity: Profile | None
    #: When the admin suspended the account (public-site LS9), or ``None``.
    suspended_at: datetime | None
    #: The plan as stored (paid-plans PP.3a), and the date a plan other than Free
    #: runs until, ``None`` on Free. A date that has passed means it counts as Free.
    plan: Plan
    plan_until: datetime | None
    #: The plan in force now, the grace counted (paid-plans PP.4), and when the grace
    #: ends while the user is in it, so the panel copies no rule.
    plan_in_force: Plan
    grace_until: datetime | None
    #: What the last seat survey stored of the user (paid-plans PP.2, D8), or
    #: ``None`` when no survey has reached them.
    seat: UserSeat | None


def _by_user(pairs: frozenset[UserExchange]) -> dict[UUID, list[str]]:
    exchanges: dict[UUID, list[str]] = {}
    for user_id, exchange in sorted(pairs, key=lambda pair: pair[1]):
        exchanges.setdefault(user_id, []).append(exchange)
    return exchanges


class ReadUsers:
    def __init__(self, source: UsersSourcePort) -> None:
        self._source = source

    async def read(self, now: datetime) -> tuple[UserState, ...]:
        users = await self._source.users()
        coverage = await self._source.coverage()
        subscriptions = await self._source.live_subscriptions()
        positions = Counter(await self._source.open_allocation_owners())
        seats = await self._source.seats()

        with_key = _by_user(coverage.active_keys)
        with_no_key = _by_user(coverage.enabled_pools - coverage.active_keys)
        return tuple(
            UserState(
                id=user.id,
                email=user.email,
                display_name=user.display_name,
                mode=user.mode,
                exchanges_with_key=tuple(with_key.get(user.id, ())),
                exchanges_with_no_key=tuple(with_no_key.get(user.id, ())),
                subscriptions=subscriptions.get(user.id, 0),
                open_positions=positions[user.id],
                last_seen_at=user.last_seen_at,
                identity=user.profile,
                suspended_at=user.suspended_at,
                plan=user.plan,
                plan_until=user.plan_until,
                plan_in_force=effective_plan(user.plan, user.plan_until, now),
                grace_until=grace_until(user.plan, user.plan_until, now),
                seat=seats.get(user.id),
            )
            for user in users
        )
