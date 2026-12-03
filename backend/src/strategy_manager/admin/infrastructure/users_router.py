"""``GET /admin/users``: every user with their state, for the admin (tasks.md F.7,
decision 8).

**A body is an explicit list.** ``AdminUserBody`` is built field by field, and it
holds no amount and no performance: the admin can support a user and understand a
discrepancy without seeing anyone's portfolio. ``test_users_router.py`` pins its
keys.

**"With no key" is what the database can say.** An exchange there has an enabled
pool and no active key. The worker's own degraded tracking lives in its process.

**Last seen** is ``last_seen_at``, at most a minute stale.

**The identity** is what the sign-up form gave: first and last name, CUIT and
country, as the privacy policy says the admin sees them (public-site LS3). It is
``null`` until the user signs up. Neither the declarations nor the acceptance
record are part of it.

**The plan** is the one stored and the date it runs until (paid-plans PP.3a), beside the
plan in force now and, while the user is in the grace after the date (PP.4), when it
ends. ``PUT /admin/users/{id}/plan``
assigns one, always recorded (D6).

**The seat** is what the margin job stored of the Cloudflare Access seats (paid-plans
PP.2, D8): held or not, and for a seat lost when and why; ``null`` when no survey has
reached the user. ``GET /admin/users/seats`` is the strip over the table: the seats held
out of the limit, by plan in force, the margin, and how many users hold none. Neither
calls Cloudflare.

**A deleted account is not listed** (account-deletion S6): its row names nobody.
``GET /admin/users/deleted-count`` says how many there are, a route of its own so
the list's body stays the list it was.

The route reads in one read-only ``REPEATABLE READ`` snapshot, in a fixed number
of statements however many users there are.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.admin.application.read_seats import ReadSeats
from strategy_manager.admin.application.read_users import ReadUsers, UserState
from strategy_manager.admin.infrastructure.users_source import (
    SqlAlchemySeatSurveySource,
    SqlAlchemyUsersSource,
)
from strategy_manager.identity.application.assign_plan import (
    AssignPlan,
    PlanAssignmentRefusedError,
)
from strategy_manager.identity.application.suspend_account import (
    SuspendAccount,
    SuspensionRefusal,
    SuspensionRefusedError,
)
from strategy_manager.identity.domain.access_seats import UserSeat
from strategy_manager.identity.domain.plan import InvalidPlanAssignmentError, Plan
from strategy_manager.identity.domain.profile import Profile
from strategy_manager.identity.domain.user import User
from strategy_manager.identity.infrastructure.account_deletion import (
    SqlAlchemyAuthoredStrategies,
)
from strategy_manager.identity.infrastructure.dependencies import current_user, require_admin
from strategy_manager.identity.infrastructure.plan_assignments import SqlAlchemyPlanAssignments
from strategy_manager.identity.infrastructure.user_repository import SqlAlchemyUserRepository
from strategy_manager.performance.infrastructure.open_positions_router import (
    SnapshotSessionDep,
)
from strategy_manager.shared.config import Settings, get_settings
from strategy_manager.shared.db import get_session
from strategy_manager.shared.infrastructure.wire import Instant
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter

router = APIRouter(
    prefix="/admin/users",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


class AdminIdentityBody(BaseModel):
    first_name: str
    last_name: str
    cuit: str
    country: str


class AdminSeatBody(BaseModel):
    """What the last seat survey stored of the user (paid-plans PP.2, D8)."""

    held: bool
    lost_at: Instant | None
    lost_reason: Literal["MARGIN", "EXPIRED"] | None


class AdminUserBody(BaseModel):
    id: UUID
    email: str
    display_name: str | None
    mode: str
    exchanges_with_key: list[str]
    exchanges_with_no_key: list[str]
    subscriptions: int
    open_positions: int
    last_seen_at: Instant
    identity: AdminIdentityBody | None
    suspended_at: Instant | None
    plan: str
    plan_until: Instant | None
    #: The plan in force now, the grace counted, and when the grace ends (only while in it).
    plan_in_force: Literal["FREE", "PRO", "PREMIUM"]
    grace_until: Instant | None
    seat: AdminSeatBody | None


def _seat(seat: UserSeat | None) -> AdminSeatBody | None:
    if seat is None:
        return None
    return AdminSeatBody(
        held=seat.held,
        lost_at=seat.lost_at,
        lost_reason=None if seat.lost_reason is None else seat.lost_reason.value,
    )


def _identity(profile: Profile | None) -> AdminIdentityBody | None:
    if profile is None:
        return None
    return AdminIdentityBody(
        first_name=profile.first_name,
        last_name=profile.last_name,
        cuit=profile.cuit,
        country=profile.country,
    )


def _body(state: UserState) -> AdminUserBody:
    return AdminUserBody(
        id=state.id,
        email=state.email,
        display_name=state.display_name,
        mode=state.mode.value,
        exchanges_with_key=list(state.exchanges_with_key),
        exchanges_with_no_key=list(state.exchanges_with_no_key),
        subscriptions=state.subscriptions,
        open_positions=state.open_positions,
        last_seen_at=state.last_seen_at,
        identity=_identity(state.identity),
        suspended_at=state.suspended_at,
        plan=state.plan.value,
        plan_until=state.plan_until,
        plan_in_force=state.plan_in_force.value,
        grace_until=state.grace_until,
        seat=_seat(state.seat),
    )


class HeldByPlanBody(BaseModel):
    ADMIN: int
    PREMIUM: int
    PRO: int
    FREE: int


class FreeLimitsBody(BaseModel):
    strategies: int
    subscriptions: int


class SeatStripBody(BaseModel):
    """The strip over ``/users``: what the margin job stored, never a call to Cloudflare.
    ``free_limits`` are the settings Free is held to, so the panel's "back to Free"
    warning names the numbers the server enforces rather than a copy of its own."""

    observed_at: Instant | None
    limit: int
    margin: int
    held: int
    held_by_plan: HeldByPlanBody
    users_without_seat: int
    free_limits: FreeLimitsBody


class DeletedCountBody(BaseModel):
    deleted_accounts: int


@router.get("", response_model=list[AdminUserBody])
async def list_users(session: SnapshotSessionDep) -> list[AdminUserBody]:
    states = await ReadUsers(SqlAlchemyUsersSource(session)).read(datetime.now(UTC))
    return [_body(state) for state in states]


@router.get("/seats", response_model=SeatStripBody)
async def seat_strip(
    session: SnapshotSessionDep, settings: Annotated[Settings, Depends(get_settings)]
) -> SeatStripBody:
    """The Access seats held out of the limit, by plan in force, the margin, and how
    many users hold none (paid-plans PP.2, S2)."""
    strip = await ReadSeats(
        SqlAlchemySeatSurveySource(session),
        limit=settings.access_seat_limit,
        margin=settings.access_seat_margin,
        admin_email=settings.admin_email,
    ).read(datetime.now(UTC))
    return SeatStripBody(
        observed_at=strip.observed_at,
        limit=strip.limit,
        margin=strip.margin,
        held=strip.held,
        held_by_plan=HeldByPlanBody(
            ADMIN=strip.held_by_plan.admin,
            PREMIUM=strip.held_by_plan.premium,
            PRO=strip.held_by_plan.pro,
            FREE=strip.held_by_plan.free,
        ),
        users_without_seat=strip.users_without_seat,
        free_limits=FreeLimitsBody(
            strategies=settings.plan_free_strategies,
            subscriptions=settings.plan_free_subscriptions,
        ),
    )


@router.get("/deleted-count", response_model=DeletedCountBody)
async def deleted_count(session: SnapshotSessionDep) -> DeletedCountBody:
    return DeletedCountBody(
        deleted_accounts=await SqlAlchemyUserRepository(session).count_deleted()
    )


class SuspensionRequest(BaseModel):
    """Exactly ``{"suspended": true}`` or ``{"suspended": false}``: no reason is
    stored (PS.13 S2), so a reason sent along is refused rather than dropped."""

    model_config = ConfigDict(extra="forbid")

    suspended: StrictBool


@router.put("/{user_id}/suspension", status_code=204)
async def set_suspension(
    user_id: UUID,
    body: SuspensionRequest,
    admin: Annotated[User, Depends(current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Suspends the account or lifts its suspension (public-site LS9, PS.13 S1)."""
    use_case = SuspendAccount(
        SqlAlchemyUserRepository(session),
        SqlAlchemyAuthoredStrategies(session, user_id),
        PoolLockAdapter(session),
        session,
    )
    try:
        await use_case.execute(
            admin_id=admin.id, user_id=user_id, suspended=body.suspended, now=datetime.now(UTC)
        )
    except SuspensionRefusedError as refused:
        # Nothing was written, but the pool locks may still be held: end the transaction.
        await session.rollback()
        status = 404 if refused.refusal is SuspensionRefusal.USER_NOT_FOUND else 409
        raise HTTPException(status_code=status, detail={"error": refused.refusal.value}) from None


class PlanRequest(BaseModel):
    """``{"plan": "PRO", "until": "<an instant with its zone>"}``, or ``{"plan":
    "FREE", "until": null}``. Both keys are required and nothing else is taken: no
    reason is stored, so one sent along is refused rather than dropped."""

    model_config = ConfigDict(extra="forbid")

    plan: Plan
    until: AwareDatetime | None


@router.put("/{user_id}/plan", status_code=204)
async def set_plan(
    user_id: UUID,
    body: PlanRequest,
    admin: Annotated[User, Depends(current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Assigns a plan until a date, or moves the user back to Free, and records it
    (paid-plans PP.3a, D6)."""
    use_case = AssignPlan(SqlAlchemyPlanAssignments(session), session)
    try:
        await use_case.execute(
            admin_id=admin.id,
            user_id=user_id,
            plan=body.plan,
            until=body.until,
            now=datetime.now(UTC),
        )
    except InvalidPlanAssignmentError as invalid:
        await session.rollback()
        raise HTTPException(status_code=422, detail={"error": invalid.reason}) from None
    except PlanAssignmentRefusedError as refused:
        await session.rollback()
        raise HTTPException(status_code=404, detail={"error": refused.refusal.value}) from None
