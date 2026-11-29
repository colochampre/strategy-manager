"""``SqlAlchemyFaultSigns``: whether a discrepancy carries a sign of a system fault
(manual-trading S7, MT.5b).

A position, or a reduction, that the venue shows and the ledger does not is the user's
own trade unless the system itself could have caused it. The sign is read from what the
system wrote: the row's user has, on the row's ``(exchange, venue, settlement_currency)``
and market, an execution attempt in ``SUBMITTED`` or ``FAILED`` whose ``created_at`` falls
within ``FAULT_SIGN_WINDOW`` up to and including the row's ``first_observed_at``. A
``SUBMITTED`` attempt is one the system sent and never saw settle (Binance's lookup lag,
CLAUDE.md); a ``FAILED`` one may still have reached the venue. ``FILLED`` and
``ABORTED_EXPIRED`` attempts settled, and say nothing about a fault.

**One statement for the whole set**, however many rows are asked about: a ``UNION`` of one
branch per row, each with the row's own conditions, window included. The market is matched through
``market_spellings``, because the discrepancy is stored under the venue's bare key
(``STXUSDT``) and an attempt under the signal's spelling (``STXUSDT.P``).

**No lock, no write, no migration.** An attempt created after the first observation is
outside the window by definition, so a read that races a new attempt does not change an
answer. A failed read raises: it is never read as "no sign".
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, Integer, and_, func, literal_column, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.execution.domain.execution_attempt import ExecutionStatus
from strategy_manager.execution.domain.market_symbol import market_spellings
from strategy_manager.execution.infrastructure.models import ExecutionAttemptRow
from strategy_manager.reconciliation.application.ports import DiscrepancyRecord
from strategy_manager.reconciliation.domain.attention import FAULT_SIGN_WINDOW

_FAULT_STATUSES: tuple[str, ...] = (ExecutionStatus.SUBMITTED.value, ExecutionStatus.FAILED.value)


class SqlAlchemyFaultSigns:
    """Implements ``reconciliation.application.ports.FaultSignsPort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def fault_signs(self, rows: Sequence[DiscrepancyRecord]) -> frozenset[UUID]:
        if not rows:
            return frozenset()

        # One branch per row, each naming the row's position (a number written by this
        # code, never user input), all in one statement: a branch answers its own row.
        branches = [
            select(literal_column(str(position), Integer)).where(_sign_of(row))
            for position, row in enumerate(rows)
        ]
        found = (await self._session.execute(union(*branches))).all()

        return frozenset(rows[int(position)].id for (position,) in found)


def _sign_of(row: DiscrepancyRecord) -> ColumnElement[bool]:
    return and_(
        ExecutionAttemptRow.status.in_(_FAULT_STATUSES),
        ExecutionAttemptRow.user_id == row.user_id,
        ExecutionAttemptRow.exchange == row.exchange,
        ExecutionAttemptRow.venue == row.venue,
        ExecutionAttemptRow.settlement_currency == row.settlement_currency,
        func.upper(ExecutionAttemptRow.symbol).in_(sorted(market_spellings(row.symbol))),
        ExecutionAttemptRow.created_at >= row.first_observed_at - FAULT_SIGN_WINDOW,
        ExecutionAttemptRow.created_at <= row.first_observed_at,
    )
