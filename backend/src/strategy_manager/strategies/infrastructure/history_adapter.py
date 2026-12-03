"""Implements ``strategies.application.ports.StrategyHistoryPort`` by
composing one narrow count per provider repository, following the
``StrategyExposureAdapter`` precedent (design.md addendum 9x, § B and § C):
the consumer (``strategies``) declared the port, each provider module owns
the read over its own table, and this adapter only assembles the answer.

Read-only: nine ``SELECT count(...)`` statements, no lock, nothing written.
Locking is ``DeleteStrategy``'s job.

The reservations count is every user's, by design: deleting a strategy is the
admin's, and any user's reservation on it is history (multi-user design AD8,
owner decision 16).
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.allocation.infrastructure.repository import (
    SqlAlchemyReservationRepository,
)
from strategy_manager.execution.infrastructure.repository import (
    SqlAlchemyExecutionAttemptRepository,
)
from strategy_manager.ledger.infrastructure.repository import SqlAlchemyLedgerRepository
from strategy_manager.reconciliation.infrastructure.booking_proposal_repository import (
    SqlAlchemyBookingProposalRepository,
)
from strategy_manager.safety.infrastructure.models import SafetyEventRow
from strategy_manager.signals.infrastructure.repository import SqlAlchemySignalRepository
from strategy_manager.strategies.application.ports import StrategyHistory
from strategy_manager.strategies.infrastructure.enablement_log import SqlAlchemyEnablementLog
from strategy_manager.subscriptions.infrastructure.models import InviteCodeRow, SubscriptionRow

COUNTED_STRATEGY_REFERENCES: dict[str, tuple[str, str]] = {
    "fk_signals_strategy": ("signals", "signals"),
    "fk_reservations_strategy": ("reservations", "reservations"),
    "fk_ledger_entries_strategy": ("ledger_entries", "ledger_entries"),
    "fk_booking_proposals_strategy": ("booking_proposals", "booking_proposals"),
    "fk_strategy_enablement_events_strategy": (
        "strategy_enablement_events",
        "enablement_events",
    ),
    "fk_subscriptions_strategy": ("subscriptions", "subscriptions"),
    "fk_invite_codes_strategy": ("invite_codes", "invite_codes"),
    "fk_safety_events_strategy": ("safety_events", "safety_events"),
    # What told a seat's owner that its leverage was lowered (RD.9a, migration 0048). It
    # goes with its seat and its strategy (both keys cascade), so it is counted as the
    # subscriptions are, under their field, and never refuses.
    "fk_leverage_lowered_events_strategy": ("leverage_lowered_events", "subscriptions"),
    # One allocation's share of a shared venue close (manual-trading MT.3, migration
    # 0049). A share names an allocation that holds ledger rows of the same strategy,
    # so the strategy's ledger entries already block its deletion; it is counted
    # under them, and its key does not cascade.
    "fk_booking_proposal_shares_strategy": ("booking_proposal_shares", "ledger_entries"),
    # A strategy kept in a user's choice of what stays active (paid-plans PP.4, migration
    # 0056). Only an active strategy can be chosen, so it was enabled and its enablement
    # events are there already; the item goes with its strategy (the key cascades), so it is
    # counted under those events and never refuses.
    "fk_plan_choice_items_strategy": ("plan_choice_items", "enablement_events"),
}
"""Every foreign key into ``strategies`` that the history check counts:
constraint name -> ``(table, StrategyHistory field)``. Read by
``test_strategy_references_guard``, which compares it with ``pg_constraint``
on a database migrated to ``head``, so a migration that adds a reference
cannot leave the delete check silently stale.

``execution_attempts`` has no entry: it carries no ``strategy_id`` and reaches
a strategy through ``reservations`` and ``signals``, which the guard also pins.
"""


class StrategyHistoryAdapter:
    """Implements ``StrategyHistoryPort``."""

    def __init__(
        self,
        signals: SqlAlchemySignalRepository,
        reservations: SqlAlchemyReservationRepository,
        attempts: SqlAlchemyExecutionAttemptRepository,
        ledger: SqlAlchemyLedgerRepository,
        proposals: SqlAlchemyBookingProposalRepository,
        enablement_log: SqlAlchemyEnablementLog,
        session: AsyncSession,
    ) -> None:
        self._session = session
        self._signals = signals
        self._reservations = reservations
        self._attempts = attempts
        self._ledger = ledger
        self._proposals = proposals
        self._enablement_log = enablement_log

    async def history(self, strategy_id: UUID) -> StrategyHistory:
        return StrategyHistory(
            signals=await self._signals.count_for_strategy(strategy_id),
            reservations=await self._reservations.count_for_strategy(strategy_id),
            execution_attempts=await self._attempts.count_for_strategy(strategy_id),
            ledger_entries=await self._ledger.count_for_strategy(strategy_id),
            booking_proposals=await self._proposals.count_for_strategy(strategy_id),
            enablement_events=await self._enablement_log.count_for(strategy_id),
            subscriptions=await self._count_subscriptions(strategy_id),
            invite_codes=await self._count_invite_codes(strategy_id),
            safety_events=await self._count_safety_events(strategy_id),
        )

    async def _count_safety_events(self, strategy_id: UUID) -> int:
        """Every safety event of the strategy, of any user (subscriber-safety
        SS.10). Append-only, so each one is history that blocks. Counted here,
        as the subscriptions are, so the adapter's wiring stays as it is."""
        result = await self._session.execute(
            select(func.count())
            .select_from(SafetyEventRow)
            .where(SafetyEventRow.strategy_id == strategy_id)
        )
        return result.scalar_one()

    async def _count_invite_codes(self, strategy_id: UUID) -> int:
        """Every invitation code of the strategy, used or not (decision 41).
        Reported, never a reason to refuse: migration 0038 deletes them with
        their strategy."""
        result = await self._session.execute(
            select(func.count())
            .select_from(InviteCodeRow)
            .where(InviteCodeRow.strategy_id == strategy_id)
        )
        return result.scalar_one()

    async def _count_subscriptions(self, strategy_id: UUID) -> int:
        """Every subscription to the strategy, in any status and of any user.
        Reported, never a reason to refuse: migration 0031 deletes them with
        their strategy. Counted here until the subscriptions module has a
        repository of its own."""
        result = await self._session.execute(
            select(func.count())
            .select_from(SubscriptionRow)
            .where(SubscriptionRow.strategy_id == strategy_id)
        )
        return result.scalar_one()
