"""``ReadSeats``: the strip over ``/users`` (paid-plans PP.2, S2, D8).

What the margin job stored of the Access seats, never a call to Cloudflare: the seats held
out of the limit, by plan in force, the margin, and how many users hold none.

``held`` is every seat Cloudflare reported. The users holding one are bucketed by their
plan in force now (the admin under ``ADMIN``); a seat that matches no non-deleted user
counts under Free, so the four buckets sum to ``held``.
"""

from dataclasses import dataclass
from datetime import datetime

from strategy_manager.admin.application.ports import SeatSurveySourcePort
from strategy_manager.identity.domain.plan import Plan, effective_plan
from strategy_manager.identity.domain.user import InvalidEmailError, normalize_email


@dataclass(frozen=True, slots=True)
class HeldByPlan:
    admin: int
    premium: int
    pro: int
    free: int


@dataclass(frozen=True, slots=True)
class SeatStrip:
    observed_at: datetime | None
    limit: int
    margin: int
    held: int
    held_by_plan: HeldByPlan
    users_without_seat: int


class ReadSeats:
    def __init__(
        self, source: SeatSurveySourcePort, *, limit: int, margin: int, admin_email: str
    ) -> None:
        self._source = source
        self._limit = limit
        self._margin = margin
        try:
            self._admin_email: str | None = normalize_email(admin_email)
        except InvalidEmailError:
            self._admin_email = None

    async def read(self, now: datetime) -> SeatStrip:
        survey = await self._source.survey()
        if survey is None:
            return SeatStrip(None, self._limit, self._margin, 0, HeldByPlan(0, 0, 0, 0), 0)
        holders = await self._source.holders()
        admin = sum(1 for each in holders if each.email == self._admin_email)
        paying = {Plan.PREMIUM: 0, Plan.PRO: 0}
        for each in holders:
            if each.email == self._admin_email:
                continue
            plan = effective_plan(each.plan, each.plan_until, now)
            if plan is not Plan.FREE:
                paying[plan] += 1
        matched_paying = paying[Plan.PREMIUM] + paying[Plan.PRO]
        # Free is what is left of the seats held: a free holder, and a seat of nobody.
        free = max(survey.held - admin - matched_paying, 0)
        return SeatStrip(
            observed_at=survey.observed_at,
            limit=self._limit,
            margin=self._margin,
            held=survey.held,
            held_by_plan=HeldByPlan(
                admin=admin, premium=paying[Plan.PREMIUM], pro=paying[Plan.PRO], free=free
            ),
            users_without_seat=await self._source.users_without_seat(),
        )
