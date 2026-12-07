"""``ReadNotifications``: the signed-in user's feed (panel-redesign RD.5a).

The feed is every source's items put in one order, so it is read whole and cut
afterwards, as ``ReadMyTrades`` reads every closed operation to count and order
them. Only the sources the asked kind needs are read: ``kind=NOTICE`` reads the
deliveries and nothing else, and ``kind=DISCREPANCY`` for a user who is not the
admin reads nothing at all, so a non-admin never causes the whole-system
reconciliation read to run.

What each source gives, and the one rule each keeps, are in the contract of
RD.5 (``openspec/changes/panel-redesign/tasks.md``):

* an operation gives ``OPENED`` at its opening (when that instant is known) and,
  once closed, ``CLOSED``; a close whose cause is the user's or the strategy's own
  is an ``OPERATION`` item and any other cause is a ``SAFETY`` item. A close is
  listed from the trades alone, never again from the safety events;
* a refused opening is a ``SAFETY`` item from the safety events, and a ``NOTICE``
  item from a rejected delivery whose reason is in ``NOTICE_REASONS``, an
  allow-list: a reason that is not on it is not something the user can fix;
* a seat an author's wider stop lowered (RD.9a) is a ``NOTICE`` item of the seat's
  owner alone, from its event: ``reason`` ``STOP_CHANGED``, ``leverage`` the new one and
  ``detail`` the old and the new, as strings;
* a position the user's account holds that no strategy opened, with no sign of a system
  fault (manual-trading MT.2, MT.5b), is a ``NOTICE`` item of that user alone,
  ``MANUAL_POSITION``, from its open discrepancy; a reduction of one the user made by
  hand (``AMBIGUOUS_PARTIAL_REDUCE`` with no sign) is ``MANUAL_REDUCTION``, id
  ``reduced:<discrepancy>``. Each leaves the feed when its row resolves, and none is made
  while the reconciliation reads ``dry_run``. The same row is no ``DISCREPANCY`` item for
  the admin;
* a row that needs the owner, whatever its kind or reason (manual-trading MT.5b), is a
  ``NOTICE`` item of its user too, ``VENUE_MISMATCH``, id ``mismatch:<discrepancy>``, the
  same shape as ``MANUAL_POSITION``. An admin gets it for no row of their own, since they
  already have the ``DISCREPANCY`` item for it;
* a position the venue closed outside the system, which the system then closed in its own
  books at an estimated price (manual-trading MT.5a, cause ``RECONCILED``), is a ``NOTICE``
  item of the allocation's user alone, ``RECONCILED_CLOSE``, one per closing attempt, with
  ``detail`` ``price_source`` (``candle`` or ``mark``). The admin gets nothing from it;
* a paid plan whose date has passed (paid-plans PP.4) gives two ``NOTICE`` items, never for the
  admin or a deleted account: ``PLAN_GRACE_STARTED`` at the date and ``PLAN_GRACE_ENDING`` at
  00:00 UTC of the day before the grace's last UTC day, ids
  ``plan-grace:<plan_until>:started|ending``, ``detail`` ``plan`` and ``grace_until``;
* a payment credited (paid-plans PP.5c) is a ``NOTICE`` item, ``PAYMENT_PURCHASED``,
  ``PAYMENT_SHORT`` or ``PAYMENT_BALANCE``, id ``payment:<ledger entry>``;
* an automatic renewal (paid-plans PP.5d, D24) is a ``NOTICE`` item of its user alone, id
  ``renewal:<ledger entry>``, read from the rows the renewal job wrote and none for a deleted
  account: ``PLAN_RENEWED`` from an automatic ``PURCHASE`` (``detail`` ``plan``, ``period``,
  ``price`` drawn, ``plan_until`` the new date and ``balance`` left), and ``PLAN_NOT_RENEWED``
  from a ``RENEWAL_NOT_DONE`` (``plan``, ``period``, ``price`` it would have drawn, the
  ``balance`` that did not cover it and ``grace_until``);
* a discrepancy that needs the owner is a ``DISCREPANCY`` item for the admin, and
  none while the reconciliation reads ``dry_run``.
"""

from collections.abc import Collection
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from strategy_manager.execution.domain.market_symbol import market_key
from strategy_manager.identity.domain.plan import GRACE
from strategy_manager.notifications.application.ports import (
    AlertExpiryFacts,
    AlertExpirySourcePort,
    DiscrepancySourcePort,
    LoweredSeatFacts,
    LoweredSeatSourcePort,
    ManualPositionFacts,
    ManualPositionSourcePort,
    NoticeFacts,
    NoticeSourcePort,
    OperationFacts,
    OperationSourcePort,
    PaymentFacts,
    PaymentSourcePort,
    PlanLapseFacts,
    PlanLapseSourcePort,
    ReconciledCloseFacts,
    ReconciledCloseSourcePort,
    RefusalFacts,
    RefusalSourcePort,
    RenewalFacts,
    RenewalSourcePort,
    VenueMismatchFacts,
    VenueMismatchSourcePort,
)
from strategy_manager.notifications.domain.notification import (
    Cursor,
    FeedPage,
    NotificationEvent,
    NotificationItem,
    NotificationKind,
    kind_of_close,
    page_of,
    unseen_kinds,
)
from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.safety_event import SafetyEventKind

DEFAULT_PAGE_SIZE = 30
MAX_PAGE_SIZE = 100

#: The only rejection reasons that become a notice: each is something the user can
#: put right (link a key that can trade, isolate the margin, set the leverage, not run
#: two strategies on one pair at once: manual-trading MT.4 and MT.6).
NOTICE_REASONS: tuple[str, ...] = (
    "EXCHANGE_HAS_NO_KEY",
    "EXCHANGE_KEY_READ_ONLY",
    "MARGIN_NOT_ISOLATED",
    "LEVERAGE_CONFLICT",
    "LEVERAGE_NOT_APPLIED",
    "OPPOSITE_POSITION_HELD",
    "SAME_SIDE_POSITION_HELD",
)

#: The safety events that refuse an opening. The close kinds are not read from the
#: events: a close comes from the trades, with its cause.
REFUSAL_KINDS: tuple[SafetyEventKind, ...] = (
    SafetyEventKind.OPENING_REFUSED_LEVERAGE_CAP,
    SafetyEventKind.OPENING_REFUSED_ACCOUNT_SUSPENDED,
    SafetyEventKind.OPENING_REFUSED_AUTHOR_SUSPENDED,
    SafetyEventKind.OPENING_REFUSED_STRATEGY_OUT_OF_PLAN,
    SafetyEventKind.OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN,
)

_FROM_OPERATIONS = frozenset({NotificationKind.OPERATION, NotificationKind.SAFETY})


class ReadNotifications:
    def __init__(
        self,
        operations: OperationSourcePort,
        refusals: RefusalSourcePort,
        notices: NoticeSourcePort,
        discrepancies: DiscrepancySourcePort,
        lowered_seats: LoweredSeatSourcePort,
        manual_positions: ManualPositionSourcePort,
        reconciled_closes: ReconciledCloseSourcePort,
        venue_mismatches: VenueMismatchSourcePort,
        alert_expiries: AlertExpirySourcePort,
        plan_lapses: PlanLapseSourcePort,
        payments: PaymentSourcePort,
        renewals: RenewalSourcePort,
        clock: ClockPort,
    ) -> None:
        self._renewals = renewals
        self._alert_expiries = alert_expiries
        self._plan_lapses = plan_lapses
        self._payments = payments
        self._clock = clock
        self._venue_mismatches = venue_mismatches
        self._manual_positions = manual_positions
        self._reconciled_closes = reconciled_closes
        self._operations = operations
        self._refusals = refusals
        self._notices = notices
        self._lowered_seats = lowered_seats
        self._discrepancies = discrepancies

    async def read(
        self,
        user_id: UUID,
        *,
        is_admin: bool,
        limit: int = DEFAULT_PAGE_SIZE,
        after: Cursor | None = None,
        kind: NotificationKind | None = None,
    ) -> FeedPage:
        wanted = frozenset(NotificationKind) if kind is None else frozenset({kind})
        items = await self._items(user_id, is_admin, wanted)
        return page_of([item for item in items if kind is None or item.kind is kind], limit, after)

    async def unseen(
        self, user_id: UUID, *, is_admin: bool, since: datetime
    ) -> tuple[NotificationKind, ...]:
        items = await self._items(user_id, is_admin, frozenset(NotificationKind))
        return unseen_kinds(items, since)

    async def _items(
        self, user_id: UUID, is_admin: bool, wanted: Collection[NotificationKind]
    ) -> list[NotificationItem]:
        items: list[NotificationItem] = []
        if _FROM_OPERATIONS.intersection(wanted):
            for operation in await self._operations.operations(user_id):
                items += _operation_items(operation)
        if NotificationKind.SAFETY in wanted:
            items += [_refusal_item(r) for r in await self._refusals.refusals(user_id)]
        if NotificationKind.NOTICE in wanted:
            notices = await self._notices.notices(user_id, NOTICE_REASONS)
            items += [_notice_item(n) for n in notices]
            items += [_lowered_item(s) for s in await self._lowered_seats.lowered(user_id)]
            items += [
                _manual_item(m) for m in await self._manual_positions.manual_positions(user_id)
            ]
            items += [
                _reconciled_close_item(c)
                for c in await self._reconciled_closes.reconciled_closes(user_id)
            ]
            today = self._clock.now().astimezone(UTC).date()
            for expiry in await self._alert_expiries.alert_expiries(user_id):
                items += _alert_items(expiry, today)
            # The admin has no limit, so nothing lapses for them.
            if not is_admin:
                lapse = await self._plan_lapses.plan_lapse(user_id)
                if lapse is not None:
                    items += _plan_grace_items(lapse, self._clock.now())
            items += [_payment_item(p) for p in await self._payments.payments(user_id)]
            items += [_renewal_item(r) for r in await self._renewals.renewals(user_id)]
            # An admin already has the DISCREPANCY item for every such row, their own
            # included; the notice is for the user who cannot see the admin's page.
            if not is_admin:
                mismatches = await self._venue_mismatches.venue_mismatches(user_id)
                items += [_mismatch_item(m) for m in mismatches]
        if NotificationKind.DISCREPANCY in wanted and is_admin:
            reading = await self._discrepancies.needs_owner()
            if not reading.dry_run:
                items += [
                    NotificationItem(
                        id=f"discrepancy:{d.discrepancy_id}",
                        kind=NotificationKind.DISCREPANCY,
                        event=NotificationEvent.DISCREPANCY,
                        occurred_at=d.occurred_at,
                        reason=d.kind,
                        exchange=d.exchange,
                        venue=d.venue,
                        pair=market_key(d.symbol),
                        currency=d.currency,
                    )
                    for d in reading.needs_owner
                ]
        return items


def _operation_items(operation: OperationFacts) -> list[NotificationItem]:
    common: dict[str, Any] = {
        "strategy_id": None if operation.strategy_id is None else str(operation.strategy_id),
        "strategy_name": operation.strategy_name,
        "exchange": operation.exchange,
        "venue": operation.venue,
        "pair": operation.pair,
        "side": operation.side,
        "rehearsal": operation.rehearsal,
        "currency": operation.currency,
    }
    items: list[NotificationItem] = []
    if operation.opened_at is not None:
        items.append(
            NotificationItem(
                id=f"opened:{operation.allocation_id}",
                kind=NotificationKind.OPERATION,
                event=NotificationEvent.OPENED,
                occurred_at=operation.opened_at,
                entry_price=operation.entry_price,
                leverage=operation.leverage,
                **common,
            )
        )
    if operation.closed is not None:
        closed = operation.closed
        items.append(
            NotificationItem(
                id=f"closed:{operation.allocation_id}",
                kind=kind_of_close(closed.close_cause),
                event=NotificationEvent.CLOSED,
                occurred_at=closed.closed_at,
                exit_price=closed.exit_price,
                pnl=closed.pnl,
                close_cause=closed.close_cause,
                **common,
            )
        )
    return items


def _refusal_item(refusal: RefusalFacts) -> NotificationItem:
    return NotificationItem(
        id=f"refused:{refusal.event_id}",
        kind=NotificationKind.SAFETY,
        event=NotificationEvent.OPENING_REFUSED,
        occurred_at=refusal.occurred_at,
        reason=refusal.kind,
        strategy_id=str(refusal.strategy_id),
        strategy_name=refusal.strategy_name,
        exchange=refusal.exchange,
        venue=refusal.venue,
        pair=market_key(refusal.symbol),
        detail=dict(refusal.detail),
    )


def _notice_item(notice: NoticeFacts) -> NotificationItem:
    return NotificationItem(
        id=f"notice:{notice.delivery_id}",
        kind=NotificationKind.NOTICE,
        event=NotificationEvent.OPENING_REFUSED,
        occurred_at=notice.decided_at,
        reason=notice.reason,
        strategy_id=str(notice.strategy_id),
        strategy_name=notice.strategy_name,
        exchange=notice.exchange,
        venue=notice.venue,
        pair=market_key(notice.symbol),
        currency=notice.currency,
    )


#: The kind of discrepancy a manual reduction is (the facts carry it as the source's string).
_REDUCTION_KIND = "AMBIGUOUS_PARTIAL_REDUCE"


def _manual_item(position: ManualPositionFacts) -> NotificationItem:
    """A position (``manual:``) or a reduction (``reduced:``) the user made by hand."""
    reduction = position.kind == _REDUCTION_KIND
    return NotificationItem(
        id=f"{'reduced' if reduction else 'manual'}:{position.discrepancy_id}",
        kind=NotificationKind.NOTICE,
        event=(
            NotificationEvent.MANUAL_REDUCTION if reduction else NotificationEvent.MANUAL_POSITION
        ),
        occurred_at=position.occurred_at,
        exchange=position.exchange,
        venue=position.venue,
        pair=market_key(position.symbol),
        currency=position.currency,
    )


def _mismatch_item(mismatch: VenueMismatchFacts) -> NotificationItem:
    """The position on the pair does not match what is recorded, and the administrator
    has been told."""
    return NotificationItem(
        id=f"mismatch:{mismatch.discrepancy_id}",
        kind=NotificationKind.NOTICE,
        event=NotificationEvent.VENUE_MISMATCH,
        occurred_at=mismatch.occurred_at,
        exchange=mismatch.exchange,
        venue=mismatch.venue,
        pair=market_key(mismatch.symbol),
        currency=mismatch.currency,
    )


#: The one reason a reconciled close gives (manual-trading MT.5a).
RECONCILED_CLOSE_REASON = "RECONCILED_CLOSE"


def _reconciled_close_item(close: ReconciledCloseFacts) -> NotificationItem:
    """The position on the pair was closed at the exchange outside the system, and the system
    recorded its close at an estimated price. No ``pnl``: an estimate is not a result."""
    return NotificationItem(
        id=f"reconciled:{close.attempt_id}",
        kind=NotificationKind.NOTICE,
        event=NotificationEvent.RECONCILED_CLOSE,
        occurred_at=close.occurred_at,
        reason=RECONCILED_CLOSE_REASON,
        strategy_id=str(close.strategy_id),
        strategy_name=close.strategy_name,
        exchange=close.exchange,
        venue=close.venue,
        pair=market_key(close.symbol),
        side=close.side,
        currency=close.currency,
        exit_price=close.price,
        detail={"price_source": close.price_source},
    )


#: How many days before its expiry day the first of an alert's two notices turns on.
ALERT_WARNING_DAYS = 7


def _alert_items(expiry: AlertExpiryFacts, today: date) -> list[NotificationItem]:
    """The notices of one expiring TradingView alert whose day has come: one
    ``ALERT_WARNING_DAYS`` days before and one on the day, each from its own day at 00:00 UTC.
    Computed from the strategy's current date, so a changed or cleared date or an archived
    strategy simply stops producing them. ``today`` is the clock's UTC calendar date."""
    items: list[NotificationItem] = []
    for days_before in (ALERT_WARNING_DAYS, 0):
        starts_on = expiry.expires_on - timedelta(days=days_before)
        if today < starts_on:
            continue
        items.append(
            NotificationItem(
                id=f"alert:{expiry.strategy_id}:{expiry.expires_on.isoformat()}:{days_before}",
                kind=NotificationKind.NOTICE,
                event=NotificationEvent.ALERT_EXPIRING,
                occurred_at=datetime(starts_on.year, starts_on.month, starts_on.day, tzinfo=UTC),
                strategy_id=str(expiry.strategy_id),
                strategy_name=expiry.strategy_name,
                detail={
                    "expires_on": expiry.expires_on.isoformat(),
                    "days_before": str(days_before),
                },
            )
        )
    return items


def _grace_ending_at(grace_until: datetime) -> datetime:
    """When the second grace notice turns on: 00:00 UTC of the day before the grace's last
    UTC day. A plan date is the last second of its day, so counting days, not seconds,
    keeps the notice a whole day ahead."""
    last_day = grace_until.astimezone(UTC).date()
    day = last_day - timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _plan_grace_items(lapse: PlanLapseFacts, now: datetime) -> list[NotificationItem]:
    """The two notices of a paid plan whose date has passed (paid-plans PP.4, D9): the grace
    started, at the date, and a day before it ends. Each is present once its instant has come
    and carries the plan as stored and when the grace ends. Computed from the user's current
    plan date, so a renewal ends them (and the new date starts its own) and a move to Free
    removes them."""
    until = lapse.plan_until.astimezone(UTC)
    detail = {"plan": lapse.plan, "grace_until": (until + GRACE).isoformat()}
    items: list[NotificationItem] = []
    for suffix, event, occurred_at in (
        ("started", NotificationEvent.PLAN_GRACE_STARTED, until),
        ("ending", NotificationEvent.PLAN_GRACE_ENDING, _grace_ending_at(until + GRACE)),
    ):
        if now < occurred_at:
            continue
        items.append(
            NotificationItem(
                id=f"plan-grace:{until.isoformat()}:{suffix}",
                kind=NotificationKind.NOTICE,
                event=event,
                occurred_at=occurred_at,
                detail=dict(detail),
            )
        )
    return items


def _plain(amount: Decimal) -> str:
    """A money figure as plain decimal text with no trailing zeros: ``10`` and ``0.5``, never
    ``1E+1`` nor the ledger's 18 places."""
    return format(amount.normalize(), "f")


def _payment_item(payment: PaymentFacts) -> NotificationItem:
    """One credited payment (paid-plans PP.5c, S8, ex25), told by what it found when it arrived:
    it bought the plan (``PAYMENT_PURCHASED``), it left an armed purchase short
    (``PAYMENT_SHORT``, with what is missing), or nothing was armed and it stays in the
    balance (``PAYMENT_BALANCE``). A purchase armed whose price the balance already covered,
    refused when the payment came, is told as the last: the payment bought nothing and
    nothing is missing."""
    detail = {"amount": _plain(payment.amount), "network": payment.network}
    bought, price = payment.bought, payment.armed_price
    if bought is not None:
        event = NotificationEvent.PAYMENT_PURCHASED
        detail |= {
            "plan": bought.plan,
            "period": bought.period,
            "plan_until": bought.plan_until.astimezone(UTC).isoformat(),
            "balance": _plain(bought.balance),
        }
    elif (
        price is not None
        and payment.armed_plan is not None
        and payment.armed_period is not None
        and payment.balance < price
    ):
        event = NotificationEvent.PAYMENT_SHORT
        detail |= {
            "balance": _plain(payment.balance),
            "plan": payment.armed_plan,
            "period": payment.armed_period,
            "price": _plain(price),
            "missing": _plain(price - payment.balance),
        }
    else:
        event = NotificationEvent.PAYMENT_BALANCE
        detail |= {"balance": _plain(payment.balance)}
    return NotificationItem(
        id=f"payment:{payment.payment_id}",
        kind=NotificationKind.NOTICE,
        event=event,
        occurred_at=payment.occurred_at,
        detail=detail,
    )


def _renewal_item(renewal: RenewalFacts) -> NotificationItem:
    """One automatic renewal (paid-plans PP.5d, D24, ex25), told as its ledger row was
    written. Done (``PLAN_RENEWED``): the plan and period bought, the ``price`` drawn, the new
    ``plan_until`` and the ``balance`` left. Not done (``PLAN_NOT_RENEWED``): the plan and
    period it would have bought, its ``price``, the ``balance`` that did not cover it and when
    the grace ends, ``grace_until``. Neither reads the balance or the prices of today, so a
    payment or a price change afterwards never rewrites it."""
    until = renewal.plan_until.astimezone(UTC)
    detail = {
        "plan": renewal.plan,
        "period": renewal.period,
        "price": _plain(renewal.price),
        "balance": _plain(renewal.balance),
    }
    if renewal.done:
        event = NotificationEvent.PLAN_RENEWED
        detail["plan_until"] = until.isoformat()
    else:
        event = NotificationEvent.PLAN_NOT_RENEWED
        detail["grace_until"] = (until + GRACE).isoformat()
    return NotificationItem(
        id=f"renewal:{renewal.entry_id}",
        kind=NotificationKind.NOTICE,
        event=event,
        occurred_at=renewal.occurred_at,
        detail=detail,
    )


#: The one reason a lowered seat gives: the author's stop moved the cap under it.
LOWERED_REASON = "STOP_CHANGED"


def _lowered_item(seat: LoweredSeatFacts) -> NotificationItem:
    return NotificationItem(
        id=f"lowered:{seat.event_id}",
        kind=NotificationKind.NOTICE,
        event=NotificationEvent.LEVERAGE_LOWERED,
        occurred_at=seat.occurred_at,
        reason=LOWERED_REASON,
        strategy_id=str(seat.strategy_id),
        strategy_name=seat.strategy_name,
        leverage=Decimal(seat.new_leverage),
        detail={"from": str(seat.old_leverage), "to": str(seat.new_leverage)},
    )
