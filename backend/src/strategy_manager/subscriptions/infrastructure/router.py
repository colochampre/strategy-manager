"""``/api/subscriptions``: any signed-in user's own subscriptions.

Authentication is attached to the ROUTER, as in ``accounts/infrastructure/
pools_router.py``: the guard is `current_user`, not `require_admin`, because every
route here answers the signed-in user's OWN rows (multi-user design AD8, owner
decision 16). The use cases take that user's id on every call and the repository
filters by it, so another user's subscription is a 404 on every route.

Refusals follow the strategies router: a 404 carries a plain ``detail`` string,
and a 409 carries ``{"error": <CODE>, "message": ...}``.
"""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.domain.user import User
from strategy_manager.identity.infrastructure.dependencies import (
    current_user,
    require_complete_profile,
)
from strategy_manager.identity.infrastructure.plan_door_lock import SqlAlchemyPlanDoor
from strategy_manager.identity.infrastructure.plan_limits import plan_limits
from strategy_manager.identity.infrastructure.plan_standing import SqlAlchemyPlanStanding
from strategy_manager.ledger.application.read_symbol_holdings import ReadSymbolHoldings
from strategy_manager.ledger.infrastructure.repository import SqlAlchemyLedgerRepository
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.db import get_session
from strategy_manager.shared.domain.leverage import (
    MAX_LEVERAGE,
    NEW_SEAT_LEVERAGE,
    Leverage,
    LeverageAboveStopCap,
)
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.wire import Money
from strategy_manager.strategies.domain.enablement import Uptime, uptime
from strategy_manager.strategies.domain.invite_code import (
    InviteCodeNotLive,
    TooManyCodeAttempts,
)
from strategy_manager.strategies.domain.strategy import AllocationPercent
from strategy_manager.strategies.infrastructure.code_entry_http import (
    CODE_MAX_LENGTH,
    LINK_MAX_LENGTH,
    CodeCheckDep,
    code_refusal,
)
from strategy_manager.strategies.infrastructure.enablement_log import SqlAlchemyEnablementLog
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter
from strategy_manager.strategies.infrastructure.share_input import Share
from strategy_manager.strategies.infrastructure.uptime_view import UptimeView
from strategy_manager.subscriptions.application.change_share import ChangeShare
from strategy_manager.subscriptions.application.errors import (
    AlreadySubscribed,
    AuthorCannotLeave,
    AuthorSuspended,
    NoPoolForMarket,
    PlanLimitReached,
    StrategyArchived,
    StrategyNotFound,
    SubscriptionNotActive,
    SubscriptionNotFound,
)
from strategy_manager.subscriptions.application.leave import Leave
from strategy_manager.subscriptions.application.list_subscriptions import ListSubscriptions
from strategy_manager.subscriptions.application.ports import HeldSubscription
from strategy_manager.subscriptions.application.subscribe import Subscribe
from strategy_manager.subscriptions.domain.subscription import Subscription
from strategy_manager.subscriptions.infrastructure.adapters import (
    OpenAllocationAdapter,
    SqlAlchemyEnabledUserPools,
    SqlAlchemyInviteCodeSpend,
    SqlAlchemyStrategyLookup,
)
from strategy_manager.subscriptions.infrastructure.repository import (
    SqlAlchemySubscriptionRepository,
)

router = APIRouter(
    prefix="/subscriptions",
    tags=["subscriptions"],
    dependencies=[Depends(current_user)],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
CurrentUserDep = Annotated[User, Depends(current_user)]


#: A leverage as the API takes it: a JSON integer from 1 to the cap. Strict, so a
#: string, a fraction and ``true`` are each a 422 rather than read as a number.
LeverageInput = Annotated[int, Field(strict=True, ge=1, le=MAX_LEVERAGE)]


class SubscribeRequest(BaseModel):
    strategy_id: UUID
    allocation_percent: Share
    # A subscriber who sends none is placed at one times (decision 38).
    leverage: LeverageInput = NEW_SEAT_LEVERAGE.value
    # What lets a reader into a strategy off the list (decision 41): the link's token
    # of a LINK one, or a live invitation code, spent with the seat.
    link_token: str | None = Field(default=None, max_length=LINK_MAX_LENGTH)
    invite_code: str | None = Field(default=None, max_length=CODE_MAX_LENGTH)


class ChangeShareRequest(BaseModel):
    """Either or both; what is not sent is left as it is."""

    allocation_percent: Share | None = None
    leverage: LeverageInput | None = None

    @model_validator(mode="after")
    def _names_something(self) -> "ChangeShareRequest":
        if self.allocation_percent is None and self.leverage is None:
            raise ValueError("a change names a share, a leverage or both")
        return self


class SubscriptionView(BaseModel):
    """What a subscription looks like from outside: the user's own place in a
    strategy, in their own pool."""

    id: UUID
    strategy_id: UUID
    pool_id: int
    allocation_percent: Money
    leverage: int
    status: str
    created_at: datetime | None
    left_at: datetime | None
    ended_at: datetime | None

    @classmethod
    def of(cls, subscription: Subscription) -> "SubscriptionView":
        return cls(
            id=subscription.id,
            strategy_id=subscription.strategy_id,
            pool_id=subscription.pool_id,
            allocation_percent=subscription.allocation_percent.value,
            leverage=subscription.leverage.value,
            status=subscription.status.value,
            created_at=subscription.created_at,
            left_at=subscription.left_at,
            ended_at=subscription.ended_at,
        )


class HeldSubscriptionView(SubscriptionView):
    """A live subscription and what names its strategy to the user who holds it."""

    strategy_name: str
    author_name: str | None
    authored: bool
    exchange: str
    venue: str
    settlement_currency: str
    strategy_enabled: bool
    # The strategy's author is suspended: it opens nothing, its closes keep running.
    author_suspended: bool
    # How long the strategy has taken signals, as its author's card reads it (tasks.md L.1).
    strategy_uptime: UptimeView
    # The cap on this seat's leverage (subscriber-safety D5).
    stop_loss_pct: Money
    # Out of plan (paid-plans PP.4): this seat is past its user's limit, or its strategy is
    # past its author's. It opens nothing while its closes keep running.
    out_of_plan: bool

    @classmethod
    def of_held(
        cls, held: HeldSubscription, active: Uptime, out_of_plan: bool
    ) -> "HeldSubscriptionView":
        exchange, venue, settlement_currency = held.market
        return cls(
            **SubscriptionView.of(held.subscription).model_dump(),
            strategy_name=held.strategy_name,
            author_name=held.author_name,
            authored=held.authored,
            exchange=exchange,
            venue=venue,
            settlement_currency=settlement_currency,
            strategy_enabled=held.strategy_enabled,
            author_suspended=held.author_suspended,
            strategy_uptime=UptimeView.of(active),
            stop_loss_pct=held.stop_loss_pct,
            out_of_plan=out_of_plan,
        )


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"error": code, "message": message})


@router.post(
    "",
    response_model=SubscriptionView,
    status_code=201,
    dependencies=[Depends(require_complete_profile)],
)
async def subscribe(
    body: SubscribeRequest, session: SessionDep, user: CurrentUserDep, codes: CodeCheckDep
) -> SubscriptionView:
    """A wrong link or code is the 404 of a strategy that does not exist; a dead code
    is a 410 with why, and the code limit a 429 (decision 41)."""
    use_case = Subscribe(
        subscriptions=SqlAlchemySubscriptionRepository(session),
        strategies=SqlAlchemyStrategyLookup(session),
        pools=SqlAlchemyEnabledUserPools(session),
        commit=session,
        clock=SystemClock(),
        codes=codes,
        spend=SqlAlchemyInviteCodeSpend(session),
        plan_door=_plan_door(session),
    )
    try:
        subscription = await use_case.subscribe(
            user.id,
            body.strategy_id,
            AllocationPercent(body.allocation_percent),
            Leverage(body.leverage),
            link=body.link_token,
            code=body.invite_code,
        )
    except (TooManyCodeAttempts, InviteCodeNotLive) as exc:
        # The seat may be written already when the code went meanwhile.
        await session.rollback()
        raise code_refusal(exc) from exc
    except StrategyNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StrategyArchived as exc:
        raise _conflict("STRATEGY_ARCHIVED", str(exc)) from exc
    except AuthorSuspended as exc:
        raise _conflict("AUTHOR_SUSPENDED", str(exc)) from exc
    except PlanLimitReached as exc:
        # Nothing was written, but the user row lock is still held: end the transaction.
        await session.rollback()
        raise _conflict("PLAN_LIMIT_REACHED", str(exc)) from exc
    except LeverageAboveStopCap as exc:
        raise _conflict(exc.reason_code, str(exc)) from exc
    except NoPoolForMarket as exc:
        raise _conflict("NO_POOL_FOR_MARKET", str(exc)) from exc
    except AlreadySubscribed as exc:
        raise _conflict("ALREADY_SUBSCRIBED", str(exc)) from exc
    return SubscriptionView.of(subscription)


def _plan_door(session: AsyncSession) -> SqlAlchemyPlanDoor:
    settings = get_settings()
    return SqlAlchemyPlanDoor(
        session,
        SqlAlchemyPlanStanding(session, plan_limits(settings), settings.admin_email, SystemClock()),
    )


@router.get("", response_model=list[SubscriptionView])
async def list_subscriptions(session: SessionDep, user: CurrentUserDep) -> list[SubscriptionView]:
    """The signed-in user's own subscriptions only."""
    subscriptions = await ListSubscriptions(SqlAlchemySubscriptionRepository(session)).list(
        user.id
    )
    return [SubscriptionView.of(subscription) for subscription in subscriptions]


@router.get("/held", response_model=list[HeldSubscriptionView])
async def list_held(session: SessionDep, user: CurrentUserDep) -> list[HeldSubscriptionView]:
    """The signed-in user's ACTIVE and LEAVING subscriptions, each with its strategy's
    name, author and market, public or not: a subscriber keeps what they hold when
    it turns private (decision 21). Two statements, whatever their number: the seats,
    then their strategies' enablement logs for the days active."""
    held = await SqlAlchemySubscriptionRepository(session).held(user.id)
    events = await SqlAlchemyEnablementLog(session).list_for_many(
        [each.subscription.strategy_id for each in held]
    )
    settings = get_settings()
    standing = SqlAlchemyPlanStanding(
        session, plan_limits(settings), settings.admin_email, SystemClock()
    )
    seats_out = await standing.out_of_plan_subscriptions(user.id)
    strategies_out = await standing.strategies_out_of_plan(
        list({each.subscription.strategy_id for each in held})
    )
    now = datetime.now(UTC)
    return [
        HeldSubscriptionView.of_held(
            subscription,
            uptime(events.get(subscription.subscription.strategy_id, []), now),
            subscription.subscription.id in seats_out
            or subscription.subscription.strategy_id in strategies_out,
        )
        for subscription in held
    ]


@router.post("/{subscription_id}/leave", response_model=SubscriptionView)
async def leave(
    subscription_id: UUID, session: SessionDep, user: CurrentUserDep
) -> SubscriptionView:
    use_case = Leave(
        subscriptions=SqlAlchemySubscriptionRepository(session),
        strategies=SqlAlchemyStrategyLookup(session),
        allocations=OpenAllocationAdapter(
            session,
            SqlAlchemyLedgerRepository(session),
            ReadSymbolHoldings(SqlAlchemyLedgerRepository(session)),
        ),
        pool_lock=PoolLockAdapter(session),
        commit=session,
        clock=SystemClock(),
    )
    try:
        subscription = await use_case.leave(user.id, subscription_id)
    except SubscriptionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AuthorCannotLeave as exc:
        raise _conflict("AUTHOR_CANNOT_LEAVE", str(exc)) from exc
    except SubscriptionNotActive as exc:
        raise _conflict("SUBSCRIPTION_NOT_ACTIVE", str(exc)) from exc
    return SubscriptionView.of(subscription)


@router.patch(
    "/{subscription_id}",
    response_model=SubscriptionView,
    dependencies=[Depends(require_complete_profile)],
)
async def change_share(
    subscription_id: UUID,
    body: ChangeShareRequest,
    session: SessionDep,
    user: CurrentUserDep,
) -> SubscriptionView:
    use_case = ChangeShare(
        SqlAlchemySubscriptionRepository(session),
        commit=session,
        strategies=SqlAlchemyStrategyLookup(session),
    )
    try:
        subscription = await use_case.change(
            user.id,
            subscription_id,
            None
            if body.allocation_percent is None
            else AllocationPercent(body.allocation_percent),
            leverage=None if body.leverage is None else Leverage(body.leverage),
        )
    except (SubscriptionNotFound, StrategyNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SubscriptionNotActive as exc:
        raise _conflict("SUBSCRIPTION_NOT_ACTIVE", str(exc)) from exc
    except LeverageAboveStopCap as exc:
        raise _conflict(exc.reason_code, str(exc)) from exc
    return SubscriptionView.of(subscription)
