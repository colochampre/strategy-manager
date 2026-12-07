"""The adapters behind the notifications' ports (panel-redesign RD.5a): each fills
one port from another module's own read, built the way that module's router
builds it. None of them writes, signs or calls an exchange.

* ``SqlAlchemyOperationSource``: the closed operations come from ``ReadMyTrades``
  (the derivation ``GET /performance/trades`` serves: figures, close causes,
  rehearsal flags) and the open ones from ``ReadOpenPositions`` given NO mark
  source, so no price is asked of any venue. The opening leverage of a closed
  operation is read from its opening attempt in one statement; an open
  operation's is the open positions read's own.
* ``SqlAlchemyRefusalSource``: the safety events of the three refusal kinds.
* ``SqlAlchemyNoticeSource``: the user's rejected deliveries and their strategy.
  ``outcome_detail`` is never selected.
* ``SqlAlchemyLoweredSeatSource``: the user's own seats an author's wider stop lowered.
* ``SqlAlchemyReconciledCloseSource``: the user's own closes the system booked itself at an
  estimated price (manual-trading MT.5a).
* ``SqlAlchemyManualPositionSource``: the user's own open orphans and reductions with no
  sign of a system fault (manual-trading MT.2, MT.5b).
* ``SqlAlchemyVenueMismatchSource``: the user's own rows that need the owner (MT.5b).
* ``ReconciliationDiscrepancySource``: ``ReadConfirmed``, assembled exactly as
  ``GET /reconciliation/confirmed`` assembles it.
"""

from collections.abc import Collection, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.execution.domain.execution_attempt import ExecutionCause
from strategy_manager.execution.domain.fill import RECONCILED_FILL_ID_PREFIX
from strategy_manager.execution.domain.mode_origin import Origin
from strategy_manager.execution.infrastructure.mode_origin_reader import (
    SqlAlchemyModeOriginReader,
)
from strategy_manager.execution.infrastructure.models import ExecutionAttemptRow
from strategy_manager.ledger.infrastructure.models import LedgerEntryRow
from strategy_manager.notifications.application.ports import (
    AlertExpiryFacts,
    ClosedFacts,
    DiscrepancyFacts,
    DiscrepancyReading,
    LoweredSeatFacts,
    ManualPositionFacts,
    NoticeFacts,
    OperationFacts,
    PaymentFacts,
    PlanLapseFacts,
    PurchaseFacts,
    ReconciledCloseFacts,
    RefusalFacts,
    RenewalFacts,
    VenueMismatchFacts,
)
from strategy_manager.notifications.application.read_notifications import REFUSAL_KINDS
from strategy_manager.performance.application.read_my_trades import ReadMyTrades
from strategy_manager.performance.application.read_open_positions import ReadOpenPositions
from strategy_manager.performance.infrastructure.allocation_fills_source import (
    SqlAlchemyAllocationFillsSource,
)
from strategy_manager.performance.infrastructure.confirmed_disagreement_source import (
    ConfirmedDisagreementSource,
)
from strategy_manager.performance.infrastructure.my_trades_source import SqlAlchemyMyTradesSource
from strategy_manager.performance.infrastructure.open_position_facts_source import (
    SqlAlchemyOpenPositionFactsSource,
)
from strategy_manager.reconciliation.application.confirmed_row import user_only_ids
from strategy_manager.reconciliation.application.read_confirmed import ReadConfirmed
from strategy_manager.reconciliation.application.reconciled_close import (
    CANDLE_SOURCE,
    MARK_SOURCE,
)
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyStatus
from strategy_manager.reconciliation.infrastructure.booking_proposal_repository import (
    SqlAlchemyBookingProposalRepository,
)
from strategy_manager.reconciliation.infrastructure.fault_signs import SqlAlchemyFaultSigns
from strategy_manager.reconciliation.infrastructure.reconciled_users import (
    SqlAlchemyReconciledUsers,
)
from strategy_manager.reconciliation.infrastructure.repository import (
    SqlAlchemyDiscrepancyRepository,
)
from strategy_manager.reconciliation.infrastructure.strategy_name_adapter import (
    StrategyNameAdapter,
)
from strategy_manager.safety.infrastructure.repository import SqlAlchemySafetyEventReader
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.signals.infrastructure.models import SignalDeliveryRow, SignalRow
from strategy_manager.strategies.infrastructure.models import StrategyRow
from strategy_manager.subscriptions.infrastructure.models import LeverageLoweredRow

_REJECTED = "REJECTED"


class SqlAlchemyOperationSource:
    """Implements ``OperationSourcePort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def operations(self, user_id: UUID) -> Sequence[OperationFacts]:
        session = self._session
        closed = await ReadMyTrades(
            SqlAlchemyAllocationFillsSource(session), SqlAlchemyMyTradesSource(session)
        ).read_every(user_id)
        leverage = await self._opening_leverage(user_id, [t.trade.allocation_id for t in closed])
        # Given no mark source: the read asks no venue for a price.
        open_now = await ReadOpenPositions(
            SqlAlchemyModeOriginReader(session),
            SqlAlchemyOpenPositionFactsSource(session),
            ConfirmedDisagreementSource(SqlAlchemyDiscrepancyRepository(session)),
        ).read(user_id)

        facts: list[OperationFacts] = []
        for item in closed:
            trade, figures = item.trade, item.figures
            facts.append(
                OperationFacts(
                    allocation_id=trade.allocation_id,
                    strategy_id=trade.strategy_id,
                    strategy_name=item.strategy.name,
                    exchange=trade.exchange,
                    venue=trade.venue,
                    currency=trade.settlement_currency,
                    pair=trade.pair,
                    side=trade.direction.value,
                    rehearsal=item.rehearsal,
                    opened_at=trade.opened_at,
                    entry_price=None if figures is None else figures.entry_price,
                    leverage=leverage.get(trade.allocation_id),
                    closed=ClosedFacts(
                        closed_at=trade.closed_at,
                        exit_price=None if figures is None else figures.exit_price,
                        pnl=trade.pnl,
                        close_cause=item.close_cause.value,
                    ),
                )
            )
        listed = {f.allocation_id for f in facts}
        for position in open_now.positions:
            if position.allocation_id in listed:
                continue
            figures_open = position.figures
            facts.append(
                OperationFacts(
                    allocation_id=position.allocation_id,
                    strategy_id=position.strategy_id,
                    strategy_name=position.strategy_name,
                    exchange=position.pool.exchange,
                    venue=position.pool.venue,
                    currency=position.pool.settlement_currency,
                    pair=position.markets[0] if len(position.markets) == 1 else None,
                    side=None if figures_open is None else figures_open.side.value,
                    rehearsal=position.origin is Origin.REHEARSAL,
                    opened_at=position.opened_at,
                    entry_price=None if figures_open is None else figures_open.entry_price,
                    leverage=position.leverage,
                    closed=None,
                )
            )
        return facts

    async def _opening_leverage(
        self, user_id: UUID, allocation_ids: Sequence[UUID]
    ) -> dict[UUID, Decimal]:
        """The leverage each opening attempt recorded, by reservation (one attempt
        opens a reservation, ``reservation_id`` being unique). An allocation with
        none, spot included, is absent."""
        if not allocation_ids:
            return {}
        rows = await self._session.execute(
            select(ExecutionAttemptRow.reservation_id, ExecutionAttemptRow.leverage).where(
                ExecutionAttemptRow.user_id == user_id,
                ExecutionAttemptRow.reservation_id.in_(allocation_ids),
                ExecutionAttemptRow.leverage.is_not(None),
            )
        )
        return {row[0]: Decimal(row[1]) for row in rows.all()}


class SqlAlchemyRefusalSource:
    """Implements ``RefusalSourcePort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._reader = SqlAlchemySafetyEventReader(session)

    async def refusals(self, user_id: UUID) -> Sequence[RefusalFacts]:
        events = await self._reader.of_kinds(user_id, REFUSAL_KINDS)
        return [
            RefusalFacts(
                event_id=e.id,
                kind=e.kind.value,
                strategy_id=e.strategy_id,
                strategy_name=e.strategy_name,
                exchange=e.exchange,
                venue=e.venue,
                symbol=e.symbol,
                occurred_at=e.occurred_at,
                detail=dict(e.detail),
            )
            for e in events
        ]


class SqlAlchemyNoticeSource:
    """Implements ``NoticeSourcePort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def notices(self, user_id: UUID, reasons: Collection[str]) -> Sequence[NoticeFacts]:
        rows = await self._session.execute(
            select(
                SignalDeliveryRow.id,
                SignalDeliveryRow.outcome_reason,
                StrategyRow.id,
                StrategyRow.name,
                StrategyRow.exchange,
                StrategyRow.venue,
                StrategyRow.settlement_currency,
                SignalRow.symbol,
                SignalDeliveryRow.decided_at,
            )
            .join(SignalRow, SignalRow.id == SignalDeliveryRow.signal_id)
            .join(StrategyRow, StrategyRow.id == SignalRow.strategy_id)
            .where(
                SignalDeliveryRow.user_id == user_id,
                SignalDeliveryRow.status == _REJECTED,
                SignalDeliveryRow.outcome_reason.in_(list(reasons)),
                SignalDeliveryRow.decided_at.is_not(None),
            )
        )
        return [
            NoticeFacts(
                delivery_id=row[0],
                reason=row[1],
                strategy_id=row[2],
                strategy_name=row[3],
                exchange=row[4],
                venue=row[5],
                currency=row[6],
                symbol=row[7],
                decided_at=row[8],
            )
            for row in rows.all()
        ]


async def _reconciliation_is_dry(session: AsyncSession, settings: Settings) -> bool:
    """``dry_run`` as ``GET /reconciliation/confirmed`` says it: the brake, or a scan that
    skips every user (nothing is compared for anyone then). Every reconciliation notice
    follows it."""
    return settings.dry_run or not await SqlAlchemyReconciledUsers(session).anyone()


def _confirmed_reader(session: AsyncSession, settings: Settings, dry_run: bool) -> ReadConfirmed:
    """``ReadConfirmed``, assembled exactly as ``GET /reconciliation/confirmed`` assembles it."""
    return ReadConfirmed(
        discrepancies=SqlAlchemyDiscrepancyRepository(session),
        proposals=SqlAlchemyBookingProposalRepository(session),
        names=StrategyNameAdapter(session),
        clock=SystemClock(),
        grace_seconds=settings.reconciliation_auto_booking_grace_seconds,
        dry_run=dry_run,
        fault_signs=SqlAlchemyFaultSigns(session),
        reconciled_close_grace_seconds=settings.reconciliation_reconciled_close_grace_seconds,
    )


class ReconciliationDiscrepancySource:
    """Implements ``DiscrepancySourcePort``. Whole-system, as the confirmed read
    is: the use case asks for it for an admin only."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def needs_owner(self) -> DiscrepancyReading:
        dry_run = await _reconciliation_is_dry(self._session, self._settings)
        if dry_run:
            return DiscrepancyReading(dry_run=True)
        reading = await _confirmed_reader(self._session, self._settings, dry_run).read()
        return DiscrepancyReading(
            dry_run=reading.dry_run,
            needs_owner=tuple(
                DiscrepancyFacts(
                    discrepancy_id=d.discrepancy_id,
                    exchange=d.exchange,
                    venue=d.venue,
                    currency=d.settlement_currency,
                    symbol=d.symbol,
                    kind=d.kind.value,
                    occurred_at=d.confirmed_at or d.last_observed_at,
                )
                for d in reading.needs_owner
            ),
        )


class SqlAlchemyManualPositionSource:
    """Implements ``ManualPositionSourcePort``: the user's own open, CONFIRMED
    ``NO_MATCHING_ALLOCATION`` and ``AMBIGUOUS_PARTIAL_REDUCE`` rows with no sign of a
    system fault (``user_only_ids``, the rule the operator surfaces leave them out by). The
    ``user_id`` filter is the only way in. Under ``dry_run``, as the discrepancy
    source reads it, there is nothing: the rows are stale then, not compared."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def manual_positions(self, user_id: UUID) -> Sequence[ManualPositionFacts]:
        if await _reconciliation_is_dry(self._session, self._settings):
            return []
        rows = await SqlAlchemyDiscrepancyRepository(self._session).list_discrepancies(
            status=DiscrepancyStatus.CONFIRMED, open_only=True, user_id=user_id
        )
        user_only = await user_only_ids(SqlAlchemyFaultSigns(self._session), rows)
        return [
            ManualPositionFacts(
                discrepancy_id=row.id,
                exchange=row.exchange,
                venue=row.venue,
                currency=row.settlement_currency,
                symbol=row.symbol,
                kind=row.kind.value,
                occurred_at=row.confirmed_at or row.last_observed_at,
            )
            for row in rows
            if row.id in user_only
        ]


class SqlAlchemyVenueMismatchSource:
    """Implements ``VenueMismatchSourcePort``: the user's own rows that need the owner,
    whatever their kind or reason (manual-trading MT.5b). Membership is the confirmed read's
    own, ``sort_confirmed`` through ``ReadConfirmed``, so this notice can never disagree with
    the admin's list; it is read for the one user, and filtered on ``user_id`` again here, the
    way in. Under ``dry_run`` there is nothing, as for the discrepancy source."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def venue_mismatches(self, user_id: UUID) -> Sequence[VenueMismatchFacts]:
        dry_run = await _reconciliation_is_dry(self._session, self._settings)
        if dry_run:
            return []
        reading = await _confirmed_reader(self._session, self._settings, dry_run).read(
            user_id=user_id
        )
        return [
            VenueMismatchFacts(
                discrepancy_id=d.discrepancy_id,
                exchange=d.exchange,
                venue=d.venue,
                currency=d.settlement_currency,
                symbol=d.symbol,
                occurred_at=d.confirmed_at or d.last_observed_at,
            )
            for d in reading.needs_owner
            if d.user_id == user_id
        ]


class SqlAlchemyReconciledCloseSource:
    """Implements ``ReconciledCloseSourcePort``: the user's own closing attempts of cause
    ``RECONCILED`` (manual-trading MT.5a), each with the one ledger row it wrote and the
    name of its strategy. The ``user_id`` filter, on the attempt AND on the row, is the only
    way in, so another user's close is never read. ``price_source`` is read from the fill id
    the writer stamped (``reconciled-candle-...`` or ``reconciled-mark-...``); an id that says
    neither is read as ``unknown``, never guessed."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def reconciled_closes(self, user_id: UUID) -> Sequence[ReconciledCloseFacts]:
        rows = await self._session.execute(
            select(
                ExecutionAttemptRow.id,
                StrategyRow.id,
                StrategyRow.name,
                ExecutionAttemptRow.exchange,
                ExecutionAttemptRow.venue,
                ExecutionAttemptRow.settlement_currency,
                ExecutionAttemptRow.symbol,
                ExecutionAttemptRow.side,
                LedgerEntryRow.price,
                LedgerEntryRow.exchange_fill_id,
                LedgerEntryRow.filled_at,
            )
            .join(LedgerEntryRow, LedgerEntryRow.execution_attempt_id == ExecutionAttemptRow.id)
            .join(StrategyRow, StrategyRow.id == LedgerEntryRow.strategy_id)
            .where(
                ExecutionAttemptRow.user_id == user_id,
                ExecutionAttemptRow.cause == ExecutionCause.RECONCILED.value,
                LedgerEntryRow.user_id == user_id,
            )
        )
        return [
            ReconciledCloseFacts(
                attempt_id=row[0],
                strategy_id=row[1],
                strategy_name=row[2],
                exchange=row[3],
                venue=row[4],
                currency=row[5],
                symbol=row[6],
                # The closing side of a SELL ends a long.
                side="LONG" if row[7] == "SELL" else "SHORT",
                price=Decimal(row[8]),
                price_source=_price_source(row[9]),
                occurred_at=row[10],
            )
            for row in rows.all()
        ]


def _price_source(fill_id: str) -> str:
    for source in (CANDLE_SOURCE, MARK_SOURCE):
        if fill_id.startswith(f"{RECONCILED_FILL_ID_PREFIX}{source}-"):
            return source
    return "unknown"


class SqlAlchemyLoweredSeatSource:
    """Implements ``LoweredSeatSourcePort``: the user's own events, with the name of
    their strategy. The ``user_id`` filter is the only way in, so another user's seat
    is never read."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lowered(self, user_id: UUID) -> Sequence[LoweredSeatFacts]:
        rows = await self._session.execute(
            select(
                LeverageLoweredRow.id,
                LeverageLoweredRow.strategy_id,
                StrategyRow.name,
                LeverageLoweredRow.old_leverage,
                LeverageLoweredRow.new_leverage,
                LeverageLoweredRow.occurred_at,
            )
            .join(StrategyRow, StrategyRow.id == LeverageLoweredRow.strategy_id)
            .where(LeverageLoweredRow.user_id == user_id)
        )
        return [
            LoweredSeatFacts(
                event_id=row[0],
                strategy_id=row[1],
                strategy_name=row[2],
                old_leverage=row[3],
                new_leverage=row[4],
                occurred_at=row[5],
            )
            for row in rows.all()
        ]


class SqlAlchemyPlanLapseSource:
    """Implements ``PlanLapseSourcePort``: the user's own stored paid plan. A deleted
    account keeps its plan row and is told nothing."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def plan_lapse(self, user_id: UUID) -> PlanLapseFacts | None:
        row = (
            await self._session.execute(
                text(
                    "SELECT plan, plan_until FROM users "
                    "WHERE id = :id AND deleted_at IS NULL "
                    "AND plan <> 'FREE' AND plan_until IS NOT NULL"
                ),
                {"id": user_id},
            )
        ).one_or_none()
        return None if row is None else PlanLapseFacts(plan=row[0], plan_until=row[1])


class SqlAlchemyPaymentSource:
    """Implements ``PaymentSourcePort``: the user's own ``PAYMENT`` rows of the ledger
    (paid-plans PP.5c). A deleted account is told nothing.

    What a payment bought is the ``PURCHASE`` row written in the same transaction, which is
    the next row of that user at the very same instant. Ledger rows are never changed, so a
    payment's notice never changes with the purchase armed later: ``armed_*`` is what the
    payment row itself recorded, price included. It is never priced from today's settings,
    which would change the notice, or flip it to ``PAYMENT_BALANCE``, with a price change."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def payments(self, user_id: UUID) -> Sequence[PaymentFacts]:
        rows = await self._session.execute(
            text(
                "SELECT e.id, e.created_at, e.network, e.amount, e.balance_after, "
                "e.plan, e.period, p.plan, p.period, p.plan_until_after, p.balance_after, "
                "e.armed_price "
                "FROM billing_entries e "
                "JOIN users u ON u.id = e.user_id AND u.deleted_at IS NULL "
                "LEFT JOIN LATERAL ("
                "  SELECT b.kind, b.created_at, b.plan, b.period, b.plan_until_after, "
                "    b.balance_after, b.automatic "
                "  FROM billing_entries b "
                "  WHERE b.user_id = e.user_id AND b.seq > e.seq "
                "  ORDER BY b.seq LIMIT 1"
                ") p ON p.kind = 'PURCHASE' AND p.created_at = e.created_at "
                # The renewal job's purchase is its own, never what a payment bought: it
                # can be stamped with a payment's instant and follow it directly (D24).
                "AND NOT p.automatic "
                "WHERE e.user_id = :id AND e.kind = 'PAYMENT' "
                "ORDER BY e.seq"
            ),
            {"id": user_id},
        )
        return [self._facts(row) for row in rows.all()]

    def _facts(self, row: Any) -> PaymentFacts:
        armed_plan, armed_period = row[5], row[6]
        armed_price = row[11]
        bought = (
            None
            if row[7] is None
            else PurchaseFacts(plan=row[7], period=row[8], plan_until=row[9], balance=row[10])
        )
        return PaymentFacts(
            payment_id=row[0],
            occurred_at=row[1],
            network=row[2],
            amount=row[3],
            balance=row[4],
            armed_plan=armed_plan,
            armed_period=armed_period,
            armed_price=armed_price,
            bought=bought,
        )


class SqlAlchemyRenewalSource:
    """Implements ``RenewalSourcePort``: the user's own automatic rows of the ledger, the
    ``PURCHASE`` the renewal made and the ``RENEWAL_NOT_DONE`` it recorded (paid-plans PP.5d,
    D24). A deleted account is told nothing.

    A purchase the user made is not ``automatic``, so it is never a renewal. Nothing here
    reads a balance or a price setting: the notice is the row, as written."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def renewals(self, user_id: UUID) -> Sequence[RenewalFacts]:
        rows = await self._session.execute(
            text(
                "SELECT e.id, e.created_at, e.kind, e.plan, e.period, e.amount, e.armed_price, "
                "e.balance_after, e.plan_until_before, e.plan_until_after "
                "FROM billing_entries e "
                "JOIN users u ON u.id = e.user_id AND u.deleted_at IS NULL "
                "WHERE e.user_id = :id AND e.automatic "
                "AND e.kind IN ('PURCHASE', 'RENEWAL_NOT_DONE') "
                "ORDER BY e.seq"
            ),
            {"id": user_id},
        )
        return [self._facts(row) for row in rows.all()]

    def _facts(self, row: Any) -> RenewalFacts:
        done = row[2] == "PURCHASE"
        return RenewalFacts(
            entry_id=row[0],
            occurred_at=row[1],
            done=done,
            plan=row[3],
            period=row[4],
            price=-row[5] if done else row[6],
            balance=row[7],
            plan_until=row[9] if done else row[8],
        )


class SqlAlchemyAlertExpirySource:
    """Implements ``AlertExpirySourcePort``: the strategies the user AUTHORED that are not
    archived and carry an expiry date. The ``author_id`` filter is the only way in, so a
    subscriber, or anyone else, is never told about another author's alert."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def alert_expiries(self, user_id: UUID) -> Sequence[AlertExpiryFacts]:
        rows = await self._session.execute(
            select(
                StrategyRow.id,
                StrategyRow.name,
                StrategyRow.tv_alert_expires_on,
            ).where(
                StrategyRow.author_id == user_id,
                StrategyRow.archived_at.is_(None),
                StrategyRow.tv_alert_expires_on.is_not(None),
            )
        )
        return [
            AlertExpiryFacts(strategy_id=row[0], strategy_name=row[1], expires_on=row[2])
            for row in rows.all()
        ]
