"""SQLAlchemy implementation of ``BookingProposalRepositoryPort`` against the
``booking_proposals`` table (migration ``0023``).

Follows ``SqlAlchemyDiscrepancyRepository``'s own convention: the migration
is the schema's source of truth for every table-level constraint; this
repository's own discipline is the frozen-vs-mutable split migration
``0023``'s docstring documents -- ``insert`` writes every frozen column
exactly once, and ``mark_state`` is the ONLY method that ever changes
``state``/``decided_at``/``decided_by``/``decision_reason``/
``execution_attempt_id``, always through ``... WHERE id=:id AND
state='PENDING'`` (design.md § 3, "Concurrency without a lock table") --
never a bare ``UPDATE ... WHERE id=:id``.

``insert``'s one distinguishable, non-raising outcome is
``ux_booking_proposals_pending_per_discrepancy`` (a second PENDING proposal
for the same discrepancy), identified by the violated constraint's NAME via
``_constraint_name`` -- asyncpg wraps its own ``PostgresError`` (which
carries ``constraint_name`` directly) as ``__cause__`` of SQLAlchemy's DBAPI
wrapper exception, exactly the pattern
``tests/migrations/test_0023_booking_proposals.py`` already documents.
``insert`` runs inside its own SAVEPOINT so a caller sweeping several
discrepancies within one session/transaction can keep going past this one
collision, instead of aborting the whole transaction (design decision 6's
identical reasoning for ``SqlAlchemyBookingWriter``'s two named
``IntegrityError`` translations).
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.reconciliation.application.ports import (
    ApprovedProposalSummary,
    BookingProposalNotFound,
    BookingProposalRecord,
    NewBookingProposal,
    ProposalShare,
    ProposedFillSnapshot,
)
from strategy_manager.reconciliation.application.shared_close import shares_problem
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyKind, Observation
from strategy_manager.reconciliation.infrastructure.models import (
    BookingProposalRow,
    BookingProposalShareRow,
    ReconciliationDiscrepancyRow,
)
from strategy_manager.reconciliation.infrastructure.pool_lookup import pool_id_for
from strategy_manager.shared.domain.errors import InvariantViolation

PENDING_PER_DISCREPANCY_CONSTRAINT = "ux_booking_proposals_pending_per_discrepancy"

_PENDING = "PENDING"
_REJECTED = "REJECTED"
_APPROVED = "APPROVED"

_Row = BookingProposalRow


def _constraint_name(error: IntegrityError) -> str | None:
    """See module docstring. Identical helper to the one
    ``tests/migrations/test_0023_booking_proposals.py`` uses: reading
    ``error.orig.__cause__.constraint_name`` (NOT ``.orig.diag`` --
    psycopg's shape, not asyncpg's) is the only way this project's driver
    lets a caller identify a violated constraint BY NAME rather than by
    message text."""

    cause = error.orig.__cause__  # type: ignore[union-attr]
    return getattr(cause, "constraint_name", None)


def _require_aware(moment: datetime, what: str) -> None:
    """A naive datetime reaching a TIMESTAMPTZ column is read in the
    session's timezone: a wrong but plausible timestamp, with no error
    anywhere. Every clock in this system is timezone-aware, so a naive value
    can only be a bug, and it is refused before anything is written."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware, got naive {moment.isoformat()}")


def _fill_to_json(fill: ProposedFillSnapshot) -> dict[str, Any]:
    _require_aware(fill.filled_at, f"fill {fill.exchange_fill_id} filled_at")
    return {
        "exchange_fill_id": fill.exchange_fill_id,
        "exchange_order_id": fill.exchange_order_id,
        "side": fill.side,
        "quantity": str(fill.quantity),
        "price": str(fill.price),
        "fee": str(fill.fee),
        "fee_currency": fill.fee_currency,
        "filled_at": fill.filled_at.isoformat(),
    }


def _fill_from_json(payload: dict[str, Any]) -> ProposedFillSnapshot:
    return ProposedFillSnapshot(
        exchange_fill_id=payload["exchange_fill_id"],
        exchange_order_id=payload["exchange_order_id"],
        side=payload["side"],
        quantity=Decimal(payload["quantity"]),
        price=Decimal(payload["price"]),
        fee=Decimal(payload["fee"]),
        fee_currency=payload["fee_currency"],
        filled_at=datetime.fromisoformat(payload["filled_at"]),
    )


def _share_to_domain(row: BookingProposalShareRow) -> ProposalShare:
    return ProposalShare(
        allocation_id=row.allocation_id,
        strategy_id=row.strategy_id,
        exchange_fill_id=row.exchange_fill_id,
        quantity=row.quantity,
        fee=row.fee,
    )


def _ordered(shares: Sequence[ProposalShare]) -> tuple[ProposalShare, ...]:
    """By allocation id, then fill id: the one order every reader of a proposal's
    shares sees, whatever order the rows came back in."""
    return tuple(sorted(shares, key=lambda s: (s.allocation_id, s.exchange_fill_id)))


def _to_domain(
    row: BookingProposalRow, shares: Sequence[ProposalShare] = ()
) -> BookingProposalRecord:
    return BookingProposalRecord(
        id=row.id,
        user_id=row.user_id,
        discrepancy_id=row.discrepancy_id,
        exchange=row.exchange,
        venue=row.venue,
        settlement_currency=row.settlement_currency,
        symbol=row.symbol,
        kind=DiscrepancyKind(row.kind),
        allocation_id=row.allocation_id,
        strategy_id=row.strategy_id,
        side=row.side,
        quantity=row.quantity,
        observed_venue_net_base=row.observed_venue_net_base,
        observed_ledger_net_base=row.observed_ledger_net_base,
        observed_allocation_ids=tuple(row.observed_allocation_ids),
        fills=tuple(_fill_from_json(item) for item in row.fills),
        client_order_id=row.client_order_id,
        expires_at=row.expires_at,
        prepared_by_job_id=row.prepared_by_job_id,
        created_at=row.created_at,
        state=row.state,
        decided_at=row.decided_at,
        decided_by=row.decided_by,
        decision_reason=row.decision_reason,
        execution_attempt_id=row.execution_attempt_id,
        shares=_ordered(shares),
    )


class SqlAlchemyBookingProposalRepository:
    """Implements ``reconciliation.application.ports.BookingProposalRepositoryPort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _shares_of(
        self, proposal_ids: Sequence[UUID]
    ) -> dict[UUID, list[ProposalShare]]:
        """The shares of each proposal, in ONE statement; a proposal that closes one
        allocation has none and is absent from the answer."""
        if not proposal_ids:
            return {}
        rows = await self._session.execute(
            select(BookingProposalShareRow).where(
                BookingProposalShareRow.proposal_id.in_(list(proposal_ids))
            )
        )
        shares: dict[UUID, list[ProposalShare]] = {}
        for share in rows.scalars().all():
            shares.setdefault(share.proposal_id, []).append(_share_to_domain(share))
        return shares

    async def insert(self, proposal: NewBookingProposal) -> BookingProposalRecord | None:
        _require_aware(proposal.expires_at, "expires_at")
        if len(proposal.observed_allocation_ids) > 1 or proposal.shares:
            # A close shared by several allocations: the CHECK cannot see its
            # shares, so what they must be is asserted here, before anything is
            # written (manual-trading MT.3).
            problem = shares_problem(
                proposal.observed_allocation_ids, proposal.fills, proposal.shares
            )
            if problem is not None:
                raise InvariantViolation(
                    f"discrepancy {proposal.discrepancy_id}: refusing to freeze a shared "
                    f"close, {problem}"
                )
            if proposal.allocation_id not in proposal.observed_allocation_ids:
                raise InvariantViolation(
                    f"discrepancy {proposal.discrepancy_id}: the proposal's allocation "
                    f"{proposal.allocation_id} is not one the discrepancy observed"
                )
        pool_id = await pool_id_for(
            self._session,
            proposal.user_id,
            (proposal.exchange, proposal.venue, proposal.settlement_currency),
        )
        row = _Row(
            user_id=proposal.user_id,
            pool_id=pool_id,
            discrepancy_id=proposal.discrepancy_id,
            exchange=proposal.exchange,
            venue=proposal.venue,
            settlement_currency=proposal.settlement_currency,
            symbol=proposal.symbol,
            kind=proposal.kind.value,
            allocation_id=proposal.allocation_id,
            strategy_id=proposal.strategy_id,
            side=proposal.side,
            quantity=proposal.quantity,
            observed_venue_net_base=proposal.observed_venue_net_base,
            observed_ledger_net_base=proposal.observed_ledger_net_base,
            observed_allocation_ids=list(proposal.observed_allocation_ids),
            fills=[_fill_to_json(fill) for fill in proposal.fills],
            client_order_id=proposal.client_order_id,
            expires_at=proposal.expires_at,
            prepared_by_job_id=proposal.prepared_by_job_id,
        )
        try:
            # A SAVEPOINT, not the outer transaction -- see module
            # docstring: a caller sweeping several discrepancies in one
            # session must be able to continue past this one collision.
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
                # Inside the same SAVEPOINT: a collision on the pending key leaves
                # neither the proposal nor any of its shares behind.
                for share in proposal.shares:
                    self._session.add(
                        BookingProposalShareRow(
                            proposal_id=row.id,
                            allocation_id=share.allocation_id,
                            strategy_id=share.strategy_id,
                            exchange_fill_id=share.exchange_fill_id,
                            quantity=share.quantity,
                            fee=share.fee,
                        )
                    )
                await self._session.flush()
        except IntegrityError as error:
            if _constraint_name(error) == PENDING_PER_DISCREPANCY_CONSTRAINT:
                return None
            raise
        return _to_domain(row, proposal.shares)

    async def get_for_update(self, proposal_id: UUID) -> BookingProposalRecord:
        # Unscoped by design: the caller holds only the proposal's id and learns
        # the user from the record returned (see the port's docstring).
        #
        # ``FOR UPDATE`` is load-bearing for the CALLER's transaction, not
        # for this table's own CAS: ``mark_state``'s ``WHERE ... AND
        # state='PENDING'`` already re-evaluates against the committed row
        # once a blocking writer releases it, which is why this file's own
        # concurrency test still passes even with this clause removed
        # (proven during apply, then reverted -- see the commit message).
        # The lock instead protects everything the CALLER does BETWEEN
        # reading this row and calling ``mark_state`` -- Unit 6a's
        # ``ApproveBooking`` reads the freshness triple, resolves
        # ``usd_rate`` and writes ``execution_attempts``/``ledger_entries``
        # in that gap, and two unlocked approvals could both do that
        # expensive, side-effecting work before either commits, even
        # though only one of their later ``mark_state`` calls would win.
        #
        # ``populate_existing`` makes the locked read return what the database
        # holds NOW even when this session already holds the row in its
        # identity map, as ``strategies/infrastructure/repository.py`` does.
        row = (
            await self._session.execute(
                select(_Row)
                .where(_Row.id == proposal_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None:
            raise BookingProposalNotFound(f"no booking proposal {proposal_id}")
        return _to_domain(row, (await self._shares_of([row.id])).get(row.id, ()))

    async def mark_state(
        self,
        user_id: UUID,
        proposal_id: UUID,
        state: str,
        at: datetime,
        *,
        decided_by: str | None = None,
        decision_reason: str | None = None,
        execution_attempt_id: UUID | None = None,
    ) -> bool:
        _require_aware(at, "decided_at")
        # The repository's ONLY update: the CAS guard is load-bearing, not
        # style -- see module docstring and design.md § 3.
        stmt = (
            update(_Row)
            .where(_Row.id == proposal_id, _Row.user_id == user_id, _Row.state == _PENDING)
            .values(
                state=state,
                decided_at=at,
                decided_by=decided_by,
                decision_reason=decision_reason,
                execution_attempt_id=execution_attempt_id,
            )
        )
        result = cast(CursorResult[Any], await self._session.execute(stmt))
        await self._session.flush()
        return result.rowcount == 1

    async def list_pending(self, limit: int = 100) -> list[BookingProposalRecord]:
        """Every user's PENDING rows: the worker's global sweep, which approves
        each by its own record's user."""
        stmt = (
            select(_Row).where(_Row.state == _PENDING).order_by(_Row.expires_at.asc()).limit(limit)
        )
        result = await self._session.execute(stmt)
        rows = result.scalars().all()
        shares = await self._shares_of([row.id for row in rows])
        return [_to_domain(row, shares.get(row.id, ())) for row in rows]

    async def has_matching_rejection(
        self, user_id: UUID, discrepancy_id: UUID, observation: Observation
    ) -> bool:
        stmt = (
            select(_Row.id)
            .where(
                _Row.user_id == user_id,
                _Row.discrepancy_id == discrepancy_id,
                _Row.state == _REJECTED,
                _Row.kind == observation.kind.value,
                _Row.observed_venue_net_base == observation.venue_net_base,
                _Row.observed_ledger_net_base == observation.ledger_net_base,
            )
            .limit(1)
        )
        result = await self._session.execute(stmt)
        return result.first() is not None

    async def expire_pending(self, now: datetime) -> int:
        _require_aware(now, "now")
        stmt = (
            update(_Row)
            .where(_Row.state == _PENDING, _Row.expires_at <= now)
            .values(state="EXPIRED", decided_at=now)
        )
        result = cast(CursorResult[Any], await self._session.execute(stmt))
        await self._session.flush()
        return result.rowcount

    async def count_pending(self) -> int:
        """Read-only: how many PENDING rows exist (design § C6: the exact
        count of what the automatic step's limit left)."""
        result = await self._session.execute(
            select(func.count()).select_from(_Row).where(_Row.state == _PENDING)
        )
        return result.scalar_one()

    async def approved_observations(
        self, discrepancy_ids: Sequence[UUID]
    ) -> Mapping[UUID, Sequence[Observation]]:
        """Read-only, ONE statement for the whole set: the observation frozen
        by every APPROVED proposal of each discrepancy (design § D rule 2). An
        empty set answers ``{}`` without touching the database; a discrepancy
        with no APPROVED proposal is absent from the answer."""
        if not discrepancy_ids:
            return {}
        stmt = select(
            _Row.discrepancy_id,
            _Row.kind,
            _Row.observed_venue_net_base,
            _Row.observed_ledger_net_base,
        ).where(_Row.discrepancy_id.in_(list(discrepancy_ids)), _Row.state == _APPROVED)
        answer: dict[UUID, list[Observation]] = {}
        for discrepancy_id, kind, venue_net, ledger_net in (
            await self._session.execute(stmt)
        ).all():
            answer.setdefault(discrepancy_id, []).append(
                Observation(DiscrepancyKind(kind), venue_net, ledger_net)
            )
        return answer

    async def approved_since(self, since: datetime) -> Sequence[ApprovedProposalSummary]:
        """Read-only, ONE statement: every APPROVED proposal decided at or
        after ``since``, plus every APPROVED proposal whose discrepancy is
        still open however old (note N8: a booking still waiting for the scan
        is not history yet)."""
        _require_aware(since, "since")
        is_open = ReconciliationDiscrepancyRow.resolved_at.is_(None)
        stmt = (
            select(
                _Row.id,
                _Row.discrepancy_id,
                _Row.exchange,
                _Row.venue,
                _Row.settlement_currency,
                _Row.symbol,
                _Row.kind,
                _Row.strategy_id,
                _Row.allocation_id,
                _Row.side,
                _Row.quantity,
                _Row.observed_venue_net_base,
                _Row.observed_ledger_net_base,
                func.jsonb_array_length(_Row.fills),
                _Row.decided_at,
                _Row.decided_by,
                _Row.execution_attempt_id,
                is_open,
            )
            .join(
                ReconciliationDiscrepancyRow,
                ReconciliationDiscrepancyRow.id == _Row.discrepancy_id,
            )
            .where(_Row.state == _APPROVED, or_(_Row.decided_at >= since, is_open))
        )
        return [
            ApprovedProposalSummary(
                proposal_id=proposal_id,
                discrepancy_id=discrepancy_id,
                exchange=exchange,
                venue=venue,
                settlement_currency=settlement_currency,
                symbol=symbol,
                kind=DiscrepancyKind(kind),
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                side=side,
                quantity=quantity,
                observed_venue_net_base=observed_venue,
                observed_ledger_net_base=observed_ledger,
                fill_count=fill_count,
                decided_at=decided_at,
                decided_by=decided_by,
                execution_attempt_id=execution_attempt_id,
                discrepancy_open=discrepancy_open,
            )
            for (
                proposal_id,
                discrepancy_id,
                exchange,
                venue,
                settlement_currency,
                symbol,
                kind,
                strategy_id,
                allocation_id,
                side,
                quantity,
                observed_venue,
                observed_ledger,
                fill_count,
                decided_at,
                decided_by,
                execution_attempt_id,
                discrepancy_open,
            ) in (await self._session.execute(stmt)).all()
        ]

    async def count_for_strategy(self, strategy_id: UUID) -> int:
        """How many booking proposals name this strategy, in ANY state
        (``REJECTED`` and ``EXPIRED`` too). Read-only: ``StrategyHistoryPort``'s
        ``booking_proposals`` count (design.md addendum 9x, § C). A proposal
        keeps ``fk_booking_proposals_strategy``, so it blocks a delete whatever
        its state."""
        # A proposal shared by several allocations names the first one's strategy in
        # its own column and every one's in its shares: either blocks the delete.
        named_by_a_share = (
            select(BookingProposalShareRow.proposal_id)
            .where(BookingProposalShareRow.strategy_id == strategy_id)
            .scalar_subquery()
        )
        result = await self._session.execute(
            select(func.count())
            .select_from(_Row)
            .where(or_(_Row.strategy_id == strategy_id, _Row.id.in_(named_by_a_share)))
        )
        return result.scalar_one()
