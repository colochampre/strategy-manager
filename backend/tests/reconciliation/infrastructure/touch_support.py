"""Seeds what makes a market "touched" for a user (manual-trading S3, MT.2): an
execution attempt of the user on the market, whatever its status.

Shared by the touched-markets query's own tests and by the router tests whose
orphans are meant to be ones the system caused, so that they keep asserting the
operator's routing."""

from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.reconciliation.infrastructure.conftest import (
    seed_reservation,
    seed_signal,
    seed_strategy,
)

BYBIT = ("bybit", "usdt-m", "USDT")


async def seed_attempt(
    factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    *,
    market: tuple[str, str, str] = BYBIT,
    symbol: str = "STXUSDT.P",
    status: str = "SUBMITTED",
) -> tuple[UUID, UUID, UUID]:
    """A strategy, a signal, a reservation of ``user_id`` (one opening attempt per
    reservation) and that attempt, on ``market`` and ``symbol``. Returns
    ``(strategy_id, allocation_id, attempt_id)``."""
    strategy_id, signal_id, allocation_id, attempt_id = uuid4(), uuid4(), uuid4(), uuid4()
    await seed_strategy(factory, strategy_id=strategy_id)
    await seed_signal(
        factory, signal_id=signal_id, strategy_id=strategy_id, idempotency_key=f"k-{signal_id}"
    )
    await seed_reservation(
        factory,
        reservation_id=allocation_id,
        strategy_id=strategy_id,
        signal_id=signal_id,
        user_id=user_id,
    )
    exchange, venue, currency = market
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO execution_attempts "
                "(id, user_id, reservation_id, exchange, venue, settlement_currency, symbol, "
                "side, quantity, status, client_order_id) "
                "VALUES (:id, :user_id, :reservation_id, :exchange, :venue, :currency, :symbol, "
                "'BUY', 0.004, :status, :client_order_id)"
            ),
            {
                "id": attempt_id,
                "user_id": user_id,
                "reservation_id": allocation_id,
                "exchange": exchange,
                "venue": venue,
                "currency": currency,
                "symbol": symbol,
                "status": status,
                "client_order_id": f"client-{attempt_id}",
            },
        )
        await session.commit()
    return strategy_id, allocation_id, attempt_id
