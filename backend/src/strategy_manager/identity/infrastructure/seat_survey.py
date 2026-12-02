"""``SqlAlchemySeatSurvey``: where the margin job keeps the Access seat survey
(paid-plans PP.2, D8; migration 0055).

Seats and users are matched by normalized e-mail (``users.email`` is stored lower-case,
and a deleted account names nobody). A seat of nobody counts in the survey's total and is
stored for no one. Every write is a statement on the caller's session: the job's one
transaction commits them with its successor.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.application.seat_survey import normalized
from strategy_manager.identity.domain.access_seats import HeldSeat, SeatLostReason
from strategy_manager.identity.domain.plan import Plan, effective_plan

# What each plan in force counts for when seats are freed: Free first, Premium last.
_RANK = {Plan.FREE: 0, Plan.PRO: 1, Plan.PREMIUM: 2}

_HELD = text(
    "INSERT INTO user_seats (user_id, held, last_sign_in, lost_at, lost_reason, observed_at) "
    "SELECT id, true, :last_sign_in, NULL, NULL, :observed_at "
    "FROM users WHERE email = :email AND deleted_at IS NULL "
    "ON CONFLICT (user_id) DO UPDATE SET held = true, last_sign_in = EXCLUDED.last_sign_in, "
    "lost_at = NULL, lost_reason = NULL, observed_at = EXCLUDED.observed_at"
)

# The last sign-in is kept: it is the last one Cloudflare reported while the seat was held.
_LOST = text(
    "INSERT INTO user_seats (user_id, held, last_sign_in, lost_at, lost_reason, observed_at) "
    "SELECT id, false, NULL, :observed_at, :reason, :observed_at "
    "FROM users WHERE email = :email AND deleted_at IS NULL "
    "ON CONFLICT (user_id) DO UPDATE SET held = false, lost_at = EXCLUDED.lost_at, "
    "lost_reason = EXCLUDED.lost_reason, observed_at = EXCLUDED.observed_at"
)

# Everyone else: a row for a user who has none, and the new moment for one who has.
_THE_REST = text(
    "INSERT INTO user_seats (user_id, held, observed_at) "
    "SELECT id, false, :observed_at FROM users WHERE deleted_at IS NULL "
    "ON CONFLICT (user_id) DO UPDATE SET observed_at = EXCLUDED.observed_at"
)

_SURVEY = text(
    "INSERT INTO seat_surveys (id, observed_at, held) VALUES (1, :observed_at, :held) "
    "ON CONFLICT (id) DO UPDATE SET observed_at = EXCLUDED.observed_at, held = EXCLUDED.held"
)


class SqlAlchemySeatSurvey:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def plan_ranks(self, now: datetime) -> Mapping[str, int]:
        rows = await self._session.execute(
            text("SELECT email, plan, plan_until FROM users WHERE deleted_at IS NULL")
        )
        return {
            normalized(email): _RANK[effective_plan(Plan(plan), until, now)]
            for email, plan, until in rows
        }

    async def previously_held(self) -> frozenset[str]:
        rows = await self._session.execute(
            text(
                "SELECT u.email FROM user_seats s JOIN users u ON u.id = s.user_id "
                "WHERE s.held AND u.deleted_at IS NULL"
            )
        )
        return frozenset(normalized(email) for (email,) in rows)

    async def record(
        self,
        *,
        observed_at: datetime,
        held: Sequence[HeldSeat],
        lost: Mapping[str, SeatLostReason],
    ) -> None:
        # The lost first, then the held: an e-mail on both sides (it cannot be, but a
        # seat held is the stronger fact) ends held.
        for email, reason in lost.items():
            await self._session.execute(
                _LOST, {"email": email, "reason": reason.value, "observed_at": observed_at}
            )
        for seat in held:
            await self._session.execute(
                _HELD,
                {
                    "email": normalized(seat.email),
                    "last_sign_in": seat.last_sign_in,
                    "observed_at": observed_at,
                },
            )
        await self._session.execute(_THE_REST, {"observed_at": observed_at})
        await self._session.execute(_SURVEY, {"observed_at": observed_at, "held": len(held)})
