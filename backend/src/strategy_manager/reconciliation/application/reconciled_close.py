"""``ReconciledClose``: the system closes, by itself, a position the venue closed outside it
(manual-trading MT.5a, S6; owner approval L12; owner rule L9: "Siempre que se puedan corregir
las discrepancias sin que intervenga el admin o el usuario, se debe hacer asi.").

**When.** A CONFIRMED, open ``ATTRIBUTABLE_FULL_CLOSE`` of a FUTURES pool (the venue flat, the
ledger open) that is still unbooked ``grace_seconds`` after it was confirmed: real venue fills
had their chance first (``PrepareBooking`` / ``AutoBookPending`` run before this in the same job),
and no booking proposal covers it any more. Never while a protective stop RESTS on that market:
that is the stop watcher's.

**How.** No order is sent. Inside the user's pool advisory lock (the very key ``AllocateCapital``
takes, ``LockKey``), FIRST the venue is read again and the market must still be flat, then the
ledger is read again and must still hold exactly the allocations and the net the discrepancy was
confirmed on. Otherwise nothing is written and the reason is logged. Then, for each open
allocation on the market: one VENUE ``execution_attempts`` row, FILLED, cause ``RECONCILED``,
``closes_allocation_id`` set and a unique client order id ``reconciled-<discrepancy>#<n>``; and one
ledger row closing the allocation's net (the opposite side, the net's quantity), fee 0 in the
settlement currency, ``filled_at`` the instant the flat venue was FIRST observed. All of them go in
one SAVEPOINT through the existing booking writer (``BookingWritePort.write_many``), never a second
ledger-writing code path.

**Price.** The close of the 1-minute MARK-price candle of the minute the flat venue was first
observed, from the venue's public data. If that read fails, the current mark price. Which one was
used is recorded in the ids: ``reconciled-candle-<discrepancy>`` or
``reconciled-mark-<discrepancy>`` (``RECONCILED_FILL_ID_PREFIX``). If both fail, nothing is
booked, a WARNING says so, and the next run tries again. The PnL of such a trade is an estimate;
the read models flag it (``estimated_price``).

**Order of locks.** The pool advisory lock first, then row locks, everywhere. The venue read is
remote and happens under the lock on purpose: only a read made while no allocation can run on this
pool proves the position is still flat at the instant the ledger is closed.

**What fails here without a log line?** Nothing: every skip inside the lock logs why, a close logs a
WARNING naming the discrepancy, user, allocations, market, pool, price source and price (never an
e-mail or a secret), and a fault in the write is not swallowed.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from uuid import UUID, uuid4

from strategy_manager.execution.application.ports import FillRecord
from strategy_manager.execution.domain.execution_attempt import (
    ExecutionAttempt,
    ExecutionCause,
    ExecutionOrigin,
    ExecutionStatus,
)
from strategy_manager.execution.domain.fill import RECONCILED_FILL_ID_PREFIX
from strategy_manager.execution.domain.order import OrderSide
from strategy_manager.reconciliation.application.market_key import market_key
from strategy_manager.reconciliation.application.ports import (
    AllocationNetsPort,
    AllocationOwnerPort,
    BookingWriteOutcome,
    BookingWritePort,
    ClosePriceReadError,
    CommitPort,
    DiscrepancyRecord,
    DiscrepancyRepositoryPort,
    PoolKey,
    PoolLockPort,
    ProposalCoveragePort,
    ReconciledClosePricesPort,
    RestingStopsPort,
    UserVenuePositionReadersPort,
    VenuePositionReadError,
)
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyStatus
from strategy_manager.reconciliation.domain.reconciled_close import (
    closing_side,
    is_reconciled_close_candidate,
)
from strategy_manager.shared.application.ports import ClockPort, UsdRateProviderPort
from strategy_manager.shared.domain.money import Currency

logger = logging.getLogger(__name__)

CANDLE_SOURCE = "candle"
MARK_SOURCE = "mark"


class ReconciledCloseOutcome(StrEnum):
    """What became of one eligible discrepancy in one run. ``CLOSED`` is the only one that
    wrote anything; every other value is a reason nothing was written, and was logged."""

    CLOSED = "CLOSED"
    PROPOSAL_COVERS = "PROPOSAL_COVERS"
    DISCREPANCY_MOVED = "DISCREPANCY_MOVED"
    STOP_RESTING = "STOP_RESTING"
    NO_VENUE_READER = "NO_VENUE_READER"
    VENUE_READ_FAILED = "VENUE_READ_FAILED"
    VENUE_NOT_FLAT = "VENUE_NOT_FLAT"
    LEDGER_MOVED = "LEDGER_MOVED"
    PRICE_UNAVAILABLE = "PRICE_UNAVAILABLE"
    ALREADY_RECORDED = "ALREADY_RECORDED"


@dataclass(frozen=True, slots=True)
class ReconciledCloseResult:
    considered: int = 0
    """The discrepancies past the grace that were eligible by kind and venue."""
    closed: int = 0
    skipped: int = 0
    outcomes: dict[UUID, str] = field(default_factory=dict)
    """Discrepancy id -> ``ReconciledCloseOutcome`` value."""


def fill_id_for(source: str, discrepancy_id: UUID) -> str:
    """The ``exchange_fill_id`` (and ``exchange_order_id``) of a reconciled ledger row: the
    prefix, where the price came from, and the discrepancy."""
    return f"{RECONCILED_FILL_ID_PREFIX}{source}-{discrepancy_id}"


class ReconciledClose:
    def __init__(
        self,
        discrepancies: DiscrepancyRepositoryPort,
        coverage: ProposalCoveragePort,
        resting_stops: RestingStopsPort,
        locks: PoolLockPort,
        venue_positions: UserVenuePositionReadersPort,
        allocation_nets: AllocationNetsPort,
        allocation_owner: AllocationOwnerPort,
        prices: ReconciledClosePricesPort,
        usd_rates: UsdRateProviderPort,
        writer: BookingWritePort,
        clock: ClockPort,
        commit: CommitPort,
        grace_seconds: int,
        dry_run: bool,
    ) -> None:
        self._discrepancies = discrepancies
        self._coverage = coverage
        self._resting_stops = resting_stops
        self._locks = locks
        self._venue_positions = venue_positions
        self._allocation_nets = allocation_nets
        self._allocation_owner = allocation_owner
        self._prices = prices
        self._usd_rates = usd_rates
        self._writer = writer
        self._clock = clock
        self._commit = commit
        self._grace = timedelta(seconds=grace_seconds)
        self._dry_run = dry_run

    async def run(self) -> ReconciledCloseResult:
        if self._dry_run:
            logger.warning("reconciled close: DRY_RUN is set, skipping -- nothing is closed")
            return ReconciledCloseResult()

        now = self._clock.now()
        rows = await self._discrepancies.list_discrepancies(
            status=DiscrepancyStatus.CONFIRMED, open_only=True
        )
        candidates = [
            row
            for row in rows
            if is_reconciled_close_candidate(row.kind, row.venue)
            and row.confirmed_at is not None
            and now - row.confirmed_at >= self._grace
        ]
        if not candidates:
            return ReconciledCloseResult()

        covered = await self._coverage.covered(candidates)
        outcomes: dict[UUID, str] = {}
        for row in sorted(candidates, key=lambda r: (r.first_observed_at, str(r.id))):
            if row.id in covered:
                logger.info(
                    "reconciled close: discrepancy %s left to its booking proposal "
                    "(PROPOSAL_COVERS)",
                    row.id,
                )
                outcomes[row.id] = ReconciledCloseOutcome.PROPOSAL_COVERS.value
                continue
            outcome = await self._close(row)
            # The commit ends the transaction the pool lock lives in, whatever the outcome.
            await self._commit.commit()
            outcomes[row.id] = outcome.value

        closed = sum(1 for o in outcomes.values() if o == ReconciledCloseOutcome.CLOSED.value)
        return ReconciledCloseResult(
            considered=len(candidates),
            closed=closed,
            skipped=len(outcomes) - closed,
            outcomes=outcomes,
        )

    async def _close(self, row: DiscrepancyRecord) -> ReconciledCloseOutcome:
        pool: PoolKey = (row.exchange, row.venue, row.settlement_currency)
        user_id = row.user_id
        market = market_key(row.symbol)

        # The pool lock first, then everything else; from here on this transaction is the
        # only actor on this user's pool.
        await self._locks.acquire(user_id, row.exchange, row.venue, row.settlement_currency)

        fresh = await self._discrepancies.get(user_id, row.id)
        if (
            fresh.resolved_at is not None
            or fresh.status is not DiscrepancyStatus.CONFIRMED
            or fresh.kind is not row.kind
            or fresh.venue_net_base != row.venue_net_base
            or fresh.ledger_net_base != row.ledger_net_base
            or set(fresh.open_allocation_ids) != set(row.open_allocation_ids)
        ):
            return self._skip(
                ReconciledCloseOutcome.DISCREPANCY_MOVED,
                row,
                "the discrepancy changed or was resolved while this waited for the pool lock",
            )
        if await self._coverage.covered([fresh]):
            return self._skip(
                ReconciledCloseOutcome.PROPOSAL_COVERS,
                row,
                "a booking proposal covers it now",
            )

        resting = {
            market_key(symbol)
            for symbol in await self._resting_stops.resting_symbols(user_id, pool)
        }
        if market in resting:
            return self._skip(
                ReconciledCloseOutcome.STOP_RESTING,
                row,
                "a protective stop still rests on the market, which is the stop watcher's",
            )

        registry = self._venue_positions.for_user(user_id)
        if registry is None:
            return self._skip(
                ReconciledCloseOutcome.NO_VENUE_READER,
                row,
                "the user has no venue reader this cycle (no active key), so the venue "
                "cannot be shown flat",
                level=logging.WARNING,
            )
        try:
            positions = await registry.for_pool(row.exchange, row.venue).open_positions(pool)
        except VenuePositionReadError as exc:
            return self._skip(
                ReconciledCloseOutcome.VENUE_READ_FAILED,
                row,
                f"the venue read failed, so it cannot be shown flat: {exc}",
                level=logging.WARNING,
            )
        if any(p.net_base != 0 for p in positions if market_key(p.symbol) == market):
            return self._skip(
                ReconciledCloseOutcome.VENUE_NOT_FLAT,
                row,
                "the venue holds a position on the market again",
            )

        nets = await self._allocation_nets.nets_for(user_id, pool, market)
        with localcontext() as context:
            context.prec = 80  # a sum of 18-decimal nets can need more than 28 digits
            total = sum(nets.values(), Decimal(0))
        if set(nets) != set(row.open_allocation_ids) or total != row.ledger_net_base:
            return self._skip(
                ReconciledCloseOutcome.LEDGER_MOVED,
                row,
                f"the ledger no longer holds the allocations the discrepancy saw "
                f"({len(nets)} open now, {len(row.open_allocation_ids)} then)",
            )

        priced = await self._price(row, market)
        if priced is None:
            return ReconciledCloseOutcome.PRICE_UNAVAILABLE
        price, source = priced

        usd_rate = await self._usd_rates.usd_rate(Currency(row.settlement_currency))
        writes = [
            await self._write_for(row, market, allocation_id, nets[allocation_id], number, price,
                                  source, usd_rate)
            for number, allocation_id in enumerate(sorted(nets), start=1)
        ]
        result = await self._writer.write_many(writes)
        if result.outcome is not BookingWriteOutcome.WRITTEN:
            return self._skip(
                ReconciledCloseOutcome.ALREADY_RECORDED,
                row,
                f"the write collided with an existing record ({result.reason}); nothing was "
                "double-booked",
                level=logging.WARNING,
            )

        logger.warning(
            "reconciled close: discrepancy %s of user %s closed in the ledger at an estimated "
            "price, allocations %s on %s in %s/%s/%s (price source %s, price %s); the venue "
            "closed the position outside this system",
            row.id,
            user_id,
            ", ".join(str(a) for a in sorted(nets)),
            market,
            row.exchange,
            row.venue,
            row.settlement_currency,
            source,
            price,
        )
        return ReconciledCloseOutcome.CLOSED

    async def _price(self, row: DiscrepancyRecord, market: str) -> tuple[Decimal, str] | None:
        """The close price and where it came from, or ``None`` when neither source answered
        (logged at WARNING: the next run tries again)."""
        try:
            price = await self._prices.candle_close(row.exchange, market, row.first_observed_at)
            if price > 0:
                return price, CANDLE_SOURCE
            logger.warning(
                "reconciled close: discrepancy %s: the candle close of %s is not a price (%s)",
                row.id,
                market,
                price,
            )
        except ClosePriceReadError as exc:
            logger.warning(
                "reconciled close: discrepancy %s: the mark-price candle of %s could not be "
                "read, falling back to the current mark price: %s",
                row.id,
                market,
                exc,
            )
        try:
            price = await self._prices.mark_price(row.exchange, market)
            if price > 0:
                return price, MARK_SOURCE
            logger.warning(
                "reconciled close: discrepancy %s: the mark price of %s is not a price (%s)",
                row.id,
                market,
                price,
            )
        except ClosePriceReadError as exc:
            logger.warning(
                "reconciled close: discrepancy %s: the current mark price of %s could not be "
                "read either: %s",
                row.id,
                market,
                exc,
            )
        logger.warning(
            "reconciled close: discrepancy %s (%s) NOT closed (PRICE_UNAVAILABLE): neither the "
            "candle nor the mark price could be read; nothing is booked and the next run tries "
            "again",
            row.id,
            market,
        )
        return None

    async def _write_for(
        self,
        row: DiscrepancyRecord,
        market: str,
        allocation_id: UUID,
        net: Decimal,
        number: int,
        price: Decimal,
        source: str,
        usd_rate: Decimal,
    ) -> tuple[ExecutionAttempt, Sequence[FillRecord]]:
        """One allocation's close: the VENUE attempt and the one ledger row that nets it to
        zero, at ``price``. The client order id is unique per discrepancy and allocation, so a
        replay collides with itself instead of booking twice."""
        side = closing_side(net)
        quantity = abs(net)
        attempt_id = uuid4()
        fill_id = fill_id_for(source, row.id)
        attempt = ExecutionAttempt(
            id=attempt_id,
            reservation_id=None,
            closes_allocation_id=allocation_id,
            exchange=row.exchange,
            venue=row.venue,
            settlement_currency=row.settlement_currency,
            symbol=market,
            side=OrderSide(side),
            quantity=quantity,
            quote_amount=None,
            leverage=None,
            status=ExecutionStatus.FILLED,
            origin=ExecutionOrigin.VENUE,
            # No order was sent: the system closed its own side of the books.
            cause=ExecutionCause.RECONCILED,
            client_order_id=f"{RECONCILED_FILL_ID_PREFIX}{row.id}#{number}",
        )
        with localcontext() as context:
            context.prec = 80  # exact: a product of 18-decimal numbers
            notional = quantity * price
        record = FillRecord(
            user_id=row.user_id,
            strategy_id=await self._allocation_owner.strategy_for(row.user_id, allocation_id),
            allocation_id=allocation_id,
            execution_attempt_id=attempt_id,
            exchange=row.exchange,
            venue=row.venue,
            settlement_currency=row.settlement_currency,
            symbol=market,
            side=side,
            quantity=quantity,
            price=price,
            fee=Decimal(0),
            fee_currency=row.settlement_currency,
            notional=notional,
            exchange_order_id=fill_id,
            exchange_fill_id=fill_id,
            # The moment the flat venue was first observed: when the close was known to have
            # happened, not when the system got round to booking it.
            filled_at=row.first_observed_at,
            usd_rate_at_fill=usd_rate,
        )
        return attempt, [record]

    def _skip(
        self,
        outcome: ReconciledCloseOutcome,
        row: DiscrepancyRecord,
        why: str,
        *,
        level: int = logging.INFO,
    ) -> ReconciledCloseOutcome:
        logger.log(
            level,
            "reconciled close: discrepancy %s of user %s on %s NOT closed (%s): %s",
            row.id,
            row.user_id,
            market_key(row.symbol),
            outcome.value,
            why,
        )
        return outcome
