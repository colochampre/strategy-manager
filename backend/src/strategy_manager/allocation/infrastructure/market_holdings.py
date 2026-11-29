"""``SqlAlchemyMarketHoldings``: implements ``MarketHoldingsPort`` (manual-trading
MT.4, S5).

A plain read, taken inside the pool advisory lock. Every opening of the user on any
market of the pool takes that same lock before it reserves, so an opening that
waited for it reads the reservation the other one committed.

What it reads, for the opening's user and its market in every spelling
(``market_spellings``):
- the ledger: each allocation whose LIVE fills net to anything but zero. A fill is
  LIVE unless its id carries ``REHEARSAL_FILL_ID_PREFIX``. A fee charged in the base
  coin subtracts, as ``symbol_holdings`` counts it, so a spot position the fee left
  a dust of is not read as one;
- the reservations: each LIVE one still PENDING or SUBMITTED, with the side its
  signal opens, so an opening that has not filled yet counts too.
"""

from uuid import UUID

from sqlalchemy import and_, case, func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.allocation.application.ports import OpeningMarket
from strategy_manager.allocation.domain.opposite_position import HeldSide
from strategy_manager.allocation.domain.reservation import ReservationStatus
from strategy_manager.allocation.infrastructure.models import ReservationRow
from strategy_manager.execution.domain.fill import REHEARSAL_FILL_ID_PREFIX
from strategy_manager.execution.domain.market_symbol import base_currency_of, market_spellings
from strategy_manager.ledger.infrastructure.models import LedgerEntryRow
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.domain.mode import Mode
from strategy_manager.signals.infrastructure.models import SignalRow

_IN_FLIGHT = (ReservationStatus.PENDING.value, ReservationStatus.SUBMITTED.value)


class SqlAlchemyMarketHoldings:
    """Read-only: this class has no method that writes."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def opening_market(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str, signal_id: UUID
    ) -> OpeningMarket:
        opening = (
            await self._session.execute(
                select(SignalRow.symbol, SignalRow.position_size).where(SignalRow.id == signal_id)
            )
        ).one_or_none()
        if opening is None:
            raise InvariantViolation(f"signal {signal_id} does not exist; nothing can open on it")
        symbol, position_size = opening
        spellings = sorted(market_spellings(symbol))

        base_currency = base_currency_of(symbol, settlement_currency)
        signed_quantity = case(
            (LedgerEntryRow.side == "BUY", LedgerEntryRow.quantity),
            else_=-LedgerEntryRow.quantity,
        )
        base_fee = case(
            (
                func.upper(LedgerEntryRow.fee_currency) == base_currency.upper(),
                LedgerEntryRow.fee,
            ),
            else_=0,
        )
        net_base = func.sum(signed_quantity - base_fee)
        filled = await self._session.execute(
            select(LedgerEntryRow.strategy_id, net_base)
            .where(
                LedgerEntryRow.user_id == user_id,
                LedgerEntryRow.exchange == exchange,
                LedgerEntryRow.venue == venue,
                LedgerEntryRow.settlement_currency == settlement_currency,
                func.upper(LedgerEntryRow.symbol).in_(spellings),
                not_(
                    LedgerEntryRow.exchange_fill_id.startswith(
                        REHEARSAL_FILL_ID_PREFIX, autoescape=True
                    )
                ),
            )
            .group_by(LedgerEntryRow.strategy_id, LedgerEntryRow.allocation_id)
            .having(net_base != 0)
        )
        in_flight = await self._session.execute(
            select(ReservationRow.strategy_id, SignalRow.position_size)
            .join(SignalRow, SignalRow.id == ReservationRow.signal_id)
            .where(
                and_(
                    ReservationRow.user_id == user_id,
                    ReservationRow.exchange == exchange,
                    ReservationRow.venue == venue,
                    ReservationRow.settlement_currency == settlement_currency,
                    ReservationRow.mode == Mode.LIVE.value,
                    ReservationRow.status.in_(_IN_FLIGHT),
                    func.upper(SignalRow.symbol).in_(spellings),
                    SignalRow.position_size != 0,
                )
            )
        )
        holdings = tuple(
            HeldSide(strategy_id=strategy_id, long=net > 0) for strategy_id, net in filled
        ) + tuple(
            HeldSide(strategy_id=strategy_id, long=size > 0) for strategy_id, size in in_flight
        )
        return OpeningMarket(symbol=symbol, long=position_size > 0, holdings=holdings)
