"""``/me/billing``: the balance, buying a plan from it and the renewal settings
(paid-plans PP.5a, S8, D13-D16, D20).

Every route is the signed-in user's own and takes no user id. The ones that spend or
arrange the balance, and the one that assigns a deposit address (PP.5b), wait on the
sign-up gate (``require_complete_profile``); reading it and cancelling an armed purchase are
ways out and do not. A refusal answers 409 with
``{"detail": {"error": "<CODE>"}}``, as the plan routes do, and writes nothing. The answers
name a person's money, so they are never cached (``NoStoreMiddleware``).

``POST /purchase`` is "paying a plan": bought at once when the balance covers it, otherwise
armed until a credited payment covers it. Nothing here moves money in: payments arrive
through ``CreditPayment``, from the scanner (PP.5c).
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.billing.application.deposit_addresses import AssignDepositAddress
from strategy_manager.billing.application.my_billing import ReadMyBilling
from strategy_manager.billing.application.use_cases import (
    ArmPurchase,
    CancelArmedPurchase,
    MoveUp,
    SetRenewal,
)
from strategy_manager.billing.domain.account import EntryKind
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.purchase import BillingRefusal, BillingRefusedError
from strategy_manager.billing.infrastructure.deposit_store import SqlAlchemyDepositAddressStore
from strategy_manager.billing.infrastructure.prices import plan_prices
from strategy_manager.billing.infrastructure.store import (
    SqlAlchemyBillingReader,
    SqlAlchemyBillingStore,
)
from strategy_manager.identity.domain.plan import Plan
from strategy_manager.identity.domain.user import User
from strategy_manager.identity.infrastructure.dependencies import (
    current_user,
    require_complete_profile,
)
from strategy_manager.identity.infrastructure.plan_limits import plan_limits
from strategy_manager.shared.config import Settings, get_settings
from strategy_manager.shared.db import get_session
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.wire import Instant, Money

router = APIRouter(prefix="/me/billing", tags=["billing"])

CurrentUserDep = Annotated[User, Depends(current_user)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def deposit_keys(settings: SettingsDep) -> dict[Network, str | None]:
    """The extended public key of each network, ``None`` where the network is not offered:
    its extended key is not set, or the key of the service its payments are read through is
    not (paid-plans D22), since an address nothing reads would take a user's money without
    ever crediting it. A dependency so a test injects its own key."""
    return {
        Network.TRON: settings.deposit_xpub_tron if settings.trongrid_api_key else None,
        Network.BSC: settings.deposit_xpub_bsc if settings.nodereal_api_key else None,
    }


DepositKeysDep = Annotated[dict[Network, str | None], Depends(deposit_keys)]


class ArmedBody(BaseModel):
    plan: Plan
    period: Period
    price: Money
    missing: Money


class MoveUpBody(BaseModel):
    plan: Plan
    until: Instant


class EntryBody(BaseModel):
    kind: EntryKind
    amount: Money
    balance_after: Money
    plan: Plan | None
    period: Period | None
    plan_until_after: Instant | None
    network: str | None
    #: A payment's transaction on its network; ``None`` on every other row.
    tx_id: str | None
    created_at: Instant


class DepositAddressBody(BaseModel):
    network: Network
    address: str


class DepositAddressRequest(BaseModel):
    network: Network


class LimitsBody(BaseModel):
    strategies: int
    subscriptions: int


class MyBillingBody(BaseModel):
    balance: Money
    #: What each paid plan costs for each period, in USDT.
    prices: dict[Plan, dict[Period, Money]]
    #: What each plan keeps active at once (S3), so the view shows the settings' own figures.
    limits: dict[Plan, LimitsBody]
    auto_renew: bool
    renewal_period: Period
    #: The lower plan the next renewal buys; ``None`` means the plan in force.
    renewal_plan: Plan | None
    armed: ArmedBody | None
    #: The period of the last purchase, which a move up converts at; ``None`` when none.
    last_purchase_period: Period | None
    #: For a running plan below Premium: what moving up would leave.
    move_up: MoveUpBody | None
    #: The ledger, newest first.
    entries: list[EntryBody]
    #: The deposit addresses already given to the user, by network. Reading assigns none.
    deposit_addresses: list[DepositAddressBody]


class PurchaseBody(BaseModel):
    plan: Plan
    period: Period


class PurchaseResult(BaseModel):
    bought: bool
    missing: Money


class MoveUpRequest(BaseModel):
    plan: Plan


class MoveUpResult(BaseModel):
    plan: Plan
    plan_until: Instant


class RenewalBody(BaseModel):
    auto_renew: bool
    period: Period
    renewal_plan: Plan | None


def _refused(refused: BillingRefusedError) -> HTTPException:
    status = 404 if refused.refusal is BillingRefusal.USER_NOT_FOUND else 409
    return HTTPException(status_code=status, detail={"error": refused.refusal.value})


def _now() -> datetime:
    return SystemClock().now()


@router.get("", response_model=MyBillingBody)
async def my_billing(
    user: CurrentUserDep, settings: SettingsDep, session: SessionDep
) -> MyBillingBody:
    billing = await ReadMyBilling(SqlAlchemyBillingReader(session), plan_prices(settings)).execute(
        user.id, _now()
    )
    return MyBillingBody(
        balance=billing.balance,
        prices=billing.prices,
        limits={
            plan: LimitsBody(strategies=each.strategies, subscriptions=each.subscriptions)
            for plan, each in plan_limits(settings).items()
        },
        auto_renew=billing.auto_renew,
        renewal_period=billing.renewal_period,
        renewal_plan=billing.renewal_plan,
        armed=None
        if billing.armed is None
        else ArmedBody(
            plan=billing.armed.plan,
            period=billing.armed.period,
            price=billing.armed.price,
            missing=billing.armed.missing,
        ),
        last_purchase_period=billing.last_purchase_period,
        move_up=None
        if billing.move_up is None
        else MoveUpBody(plan=billing.move_up.plan, until=billing.move_up.until),
        entries=[
            EntryBody(
                kind=entry.kind,
                amount=entry.amount,
                balance_after=entry.balance_after,
                plan=entry.plan,
                period=entry.period,
                plan_until_after=entry.plan_until_after,
                network=entry.network,
                tx_id=entry.tx_id,
                created_at=entry.created_at,
            )
            for entry in billing.entries
        ],
        deposit_addresses=[
            DepositAddressBody(network=given.network, address=given.address)
            for given in billing.deposit_addresses
        ],
    )


@router.post(
    "/deposit-address",
    response_model=DepositAddressBody,
    dependencies=[Depends(require_complete_profile)],
)
async def deposit_address(
    body: DepositAddressRequest,
    user: CurrentUserDep,
    xpubs: DepositKeysDep,
    session: SessionDep,
) -> DepositAddressBody:
    """The user's own address on a network, assigned the first time it is asked for.

    Opening the Plan view assigns nothing: only this request does (D21)."""
    use_case = AssignDepositAddress(SqlAlchemyDepositAddressStore(session), xpubs, session)
    try:
        given = await use_case.execute(user.id, body.network, _now())
    except BillingRefusedError as refused:
        await session.rollback()
        raise _refused(refused) from None
    return DepositAddressBody(network=given.network, address=given.address)


@router.post(
    "/purchase", response_model=PurchaseResult, dependencies=[Depends(require_complete_profile)]
)
async def purchase(
    body: PurchaseBody, user: CurrentUserDep, settings: SettingsDep, session: SessionDep
) -> PurchaseResult:
    """Pays for a plan from the balance, or arms the purchase with what is missing."""
    use_case = ArmPurchase(SqlAlchemyBillingStore(session), plan_prices(settings), session)
    try:
        outcome = await use_case.execute(user.id, body.plan, body.period, _now())
    except BillingRefusedError as refused:
        await session.rollback()
        raise _refused(refused) from None
    return PurchaseResult(bought=outcome.bought, missing=outcome.missing)


@router.delete("/purchase", status_code=204)
async def cancel_purchase(user: CurrentUserDep, session: SessionDep) -> Response:
    """Cancels the armed purchase, if there is one."""
    try:
        await CancelArmedPurchase(SqlAlchemyBillingStore(session), session).execute(user.id, _now())
    except BillingRefusedError as refused:
        await session.rollback()
        raise _refused(refused) from None
    return Response(status_code=204)


@router.post(
    "/move-up", response_model=MoveUpResult, dependencies=[Depends(require_complete_profile)]
)
async def move_up(
    body: MoveUpRequest, user: CurrentUserDep, settings: SettingsDep, session: SessionDep
) -> MoveUpResult:
    """Moves to a higher plan at once, converting the time left, charging nothing."""
    use_case = MoveUp(SqlAlchemyBillingStore(session), plan_prices(settings), session)
    try:
        moved = await use_case.execute(user.id, body.plan, _now())
    except BillingRefusedError as refused:
        await session.rollback()
        raise _refused(refused) from None
    assert moved.until is not None
    return MoveUpResult(plan=moved.plan, plan_until=moved.until)


@router.put("/renewal", status_code=204, dependencies=[Depends(require_complete_profile)])
async def set_renewal(body: RenewalBody, user: CurrentUserDep, session: SessionDep) -> Response:
    """Turns the renewal on or off, and sets its period and the lower plan it buys."""
    use_case = SetRenewal(SqlAlchemyBillingStore(session), session)
    try:
        await use_case.execute(
            user.id,
            auto_renew=body.auto_renew,
            period=body.period,
            renewal_plan=body.renewal_plan,
            now=_now(),
        )
    except BillingRefusedError as refused:
        await session.rollback()
        raise _refused(refused) from None
    return Response(status_code=204)
