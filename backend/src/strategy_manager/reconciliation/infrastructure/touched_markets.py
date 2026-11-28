"""``SqlAlchemyTouchedMarkets``: whether this system ever acted on a user's market
(manual-trading S3, MT.2).

A position the venue holds and the ledger does not is an orphan that needs an
operator only when the system could have caused it. On a market the system
never touched for that user, the user opened it by hand, and no operator can
act on it. "Touched" is read from what the system itself wrote:

- any execution attempt of the user on the same ``(exchange, venue,
  settlement_currency)`` and market, whatever its status (an attempt that was
  refused or failed may still have reached the venue); or
- any LIVE ledger fill of the user there. A rehearsal fill
  (``REHEARSAL_FILL_ID_PREFIX``) never reached a venue and does not count.

**One statement for the whole set**, however many rows are asked about: the two
tables are read together with ``UNION``. The market is matched through
``market_spellings``, because the discrepancy is stored under the venue's bare
key (``STXUSDT``), an attempt under the signal's spelling (``STXUSDT.P``) and a
fill under whatever the venue reported (``STXUSDT_PERP``).

**No lock, no write, no migration.** The answer only ever moves from untouched
to touched, so a read that races an opening errs towards "untouched" for one
poll and corrects itself on the next; the alert it would have silenced is
raised then. A failed read raises: it is never read as "never touched".
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from strategy_manager.execution.domain.fill import REHEARSAL_FILL_ID_PREFIX
from strategy_manager.execution.domain.market_symbol import market_spellings
from strategy_manager.execution.infrastructure.models import ExecutionAttemptRow
from strategy_manager.ledger.infrastructure.models import LedgerEntryRow
from strategy_manager.reconciliation.application.ports import DiscrepancyRecord

_PoolOfUser = tuple[UUID, str, str, str]


class SqlAlchemyTouchedMarkets:
    """Implements ``reconciliation.application.ports.TouchedMarketsPort``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def touched(self, rows: Sequence[DiscrepancyRecord]) -> frozenset[UUID]:
        if not rows:
            return frozenset()

        attempts = select(
            ExecutionAttemptRow.user_id,
            ExecutionAttemptRow.exchange,
            ExecutionAttemptRow.venue,
            ExecutionAttemptRow.settlement_currency,
            func.upper(ExecutionAttemptRow.symbol).label("market"),
        ).where(
            or_(
                *[
                    _on_market(
                        ExecutionAttemptRow.user_id,
                        ExecutionAttemptRow.exchange,
                        ExecutionAttemptRow.venue,
                        ExecutionAttemptRow.settlement_currency,
                        ExecutionAttemptRow.symbol,
                        row,
                    )
                    for row in rows
                ]
            )
        )
        live_fills = select(
            LedgerEntryRow.user_id,
            LedgerEntryRow.exchange,
            LedgerEntryRow.venue,
            LedgerEntryRow.settlement_currency,
            func.upper(LedgerEntryRow.symbol).label("market"),
        ).where(
            ~LedgerEntryRow.exchange_fill_id.startswith(REHEARSAL_FILL_ID_PREFIX, autoescape=True),
            or_(
                *[
                    _on_market(
                        LedgerEntryRow.user_id,
                        LedgerEntryRow.exchange,
                        LedgerEntryRow.venue,
                        LedgerEntryRow.settlement_currency,
                        LedgerEntryRow.symbol,
                        row,
                    )
                    for row in rows
                ]
            ),
        )

        found = (await self._session.execute(attempts.union(live_fills))).all()
        markets: dict[_PoolOfUser, set[str]] = {}
        for user_id, exchange, venue, currency, market in found:
            markets.setdefault((user_id, exchange, venue, currency), set()).add(market)

        return frozenset(
            row.id
            for row in rows
            if markets.get(
                (row.user_id, row.exchange, row.venue, row.settlement_currency), set()
            )
            & market_spellings(row.symbol)
        )


def _on_market(
    user_id: InstrumentedAttribute[UUID],
    exchange: InstrumentedAttribute[str],
    venue: InstrumentedAttribute[str],
    currency: InstrumentedAttribute[str],
    symbol: InstrumentedAttribute[str],
    row: DiscrepancyRecord,
) -> ColumnElement[bool]:
    return and_(
        user_id == row.user_id,
        exchange == row.exchange,
        venue == row.venue,
        currency == row.settlement_currency,
        func.upper(symbol).in_(sorted(market_spellings(row.symbol))),
    )
