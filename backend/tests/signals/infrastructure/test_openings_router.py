"""``GET /api/openings/pools/{exchange}/{venue}/{ccy}`` [DB] (skipped-openings SO.2,
owner approval L6): the signed-in user's decided openings in one pool and how many of
them were refused, by cause.

Mounted through ``create_app()`` so the ``/api`` prefix is part of what is proven, over a
real PostgreSQL session, with the real adapter. Deliveries are written raw, in the state
each case needs.
"""

from collections.abc import AsyncIterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from strategy_manager.signals.infrastructure.models import SignalDeliveryRow
from tests.identity_auth import ADMIN_HEADERS, FORGED_HEADERS, act_as, sign_in_as_admin
from tests.owner import seed_pool
from tests.signals.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
    seed_signal_row,
)
from tests.subscriptions.infrastructure import seeds

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

_PATH = "/api/openings/pools/bybit/usdt-m/USDT"
_ZEROS = {"total": 0, "skipped": 0, "capital": 0, "below_minimum": 0, "overlap": 0, "other": 0}


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)


def _app(factory: Factory, user_id: UUID) -> FastAPI:
    app = create_app()

    async def _override_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _override_get_session
    return act_as(app, user_id)


async def _get(factory: Factory, user_id: UUID, path: str = _PATH) -> tuple[int, dict[str, int]]:
    async with AsyncClient(
        transport=ASGITransport(app=_app(factory, user_id)), base_url="http://test"
    ) as api:
        response = await api.get(path, headers=ADMIN_HEADERS)
    return response.status_code, response.json() if response.status_code == 200 else {}


async def _delivery(
    factory: Factory,
    user_id: UUID,
    subscription_id: UUID,
    strategy_id: UUID,
    *,
    status: str,
    reason: str | None = None,
    opens: bool = True,
) -> None:
    signal_id = uuid4()
    await seed_signal_row(
        factory,
        signal_id=signal_id,
        strategy_id=strategy_id,
        idempotency_key=f"key-{signal_id}",
        position_size=Decimal("1"),
    )
    async with factory() as session:
        session.add(
            SignalDeliveryRow(
                id=uuid4(),
                signal_id=signal_id,
                subscription_id=subscription_id,
                user_id=user_id,
                status=status,
                outcome_reason=reason,
                opens=opens,
            )
        )
        await session.commit()


async def _world(factory: Factory) -> tuple[UUID, UUID, UUID]:
    """A user with a seat on a strategy in their bybit pool: ``(user, strategy, seat)``."""
    strategy_id = await seeds.strategy(factory)
    user_id, pool_id = await seeds.user(factory)
    assert pool_id is not None
    seat = await seeds.subscription(factory, user_id, strategy_id, pool_id)
    return user_id, strategy_id, seat


async def test_a_pool_with_no_openings_answers_zeros(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user_id, _, _ = await _world(pg_session_factory)

    assert await _get(pg_session_factory, user_id) == (200, _ZEROS)


async def test_processed_and_refused_openings_are_counted_by_cause(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user_id, strategy_id, seat = await _world(pg_session_factory)
    for status, reason in [
        ("PROCESSED", None),
        ("PROCESSED", None),
        ("REJECTED", "NO_AVAILABILITY"),
        ("REJECTED", "INSUFFICIENT_AVAILABILITY"),
        ("REJECTED", "REQUEST_BELOW_MIN_ORDER_SIZE"),
        ("REJECTED", "PARTIAL_BELOW_MIN_ORDER_SIZE"),
        ("REJECTED", "SAME_SIDE_POSITION_HELD"),
        ("REJECTED", "OPPOSITE_POSITION_HELD"),
        ("REJECTED", "EXCHANGE_KEY_READ_ONLY"),
        ("REJECTED", None),
    ]:
        await _delivery(
            pg_session_factory, user_id, seat, strategy_id, status=status, reason=reason
        )

    assert await _get(pg_session_factory, user_id) == (
        200,
        {
            "total": 10,
            "skipped": 8,
            "capital": 3,
            "below_minimum": 1,
            "overlap": 2,
            "other": 2,
        },
    )


async def test_an_opening_still_in_flight_is_left_out(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user_id, strategy_id, seat = await _world(pg_session_factory)
    await _delivery(pg_session_factory, user_id, seat, strategy_id, status="ACCEPTED")
    await _delivery(pg_session_factory, user_id, seat, strategy_id, status="PROCESSING")
    await _delivery(pg_session_factory, user_id, seat, strategy_id, status="PROCESSED")

    assert await _get(pg_session_factory, user_id) == (200, {**_ZEROS, "total": 1})


async def test_a_delivery_that_only_closes_is_left_out(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user_id, strategy_id, seat = await _world(pg_session_factory)
    await _delivery(
        pg_session_factory, user_id, seat, strategy_id, status="PROCESSED", opens=False
    )
    await _delivery(
        pg_session_factory,
        user_id,
        seat,
        strategy_id,
        status="REJECTED",
        reason="NO_AVAILABILITY",
        opens=False,
    )

    assert await _get(pg_session_factory, user_id) == (200, _ZEROS)


async def test_another_users_deliveries_on_the_same_market_are_not_counted(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user_id, strategy_id, seat = await _world(pg_session_factory)
    stranger, stranger_pool = await seeds.user(pg_session_factory)
    assert stranger_pool is not None
    stranger_seat = await seeds.subscription(
        pg_session_factory, stranger, strategy_id, stranger_pool
    )
    await _delivery(pg_session_factory, user_id, seat, strategy_id, status="PROCESSED")
    for _ in range(3):
        await _delivery(
            pg_session_factory,
            stranger,
            stranger_seat,
            strategy_id,
            status="REJECTED",
            reason="NO_AVAILABILITY",
        )

    assert await _get(pg_session_factory, user_id) == (200, {**_ZEROS, "total": 1})


async def test_another_pool_of_the_same_user_is_not_counted(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    user_id, strategy_id, seat = await _world(pg_session_factory)
    async with pg_session_factory() as session:
        other_pool = await seed_pool(session, ("pionex", "spot", "USDT"), user_id=user_id)
        await session.commit()
    other_strategy = await seeds.strategy(pg_session_factory)
    other_seat = await seeds.subscription(pg_session_factory, user_id, other_strategy, other_pool)
    await _delivery(pg_session_factory, user_id, seat, strategy_id, status="PROCESSED")
    await _delivery(
        pg_session_factory,
        user_id,
        other_seat,
        other_strategy,
        status="REJECTED",
        reason="NO_AVAILABILITY",
    )

    here = await _get(pg_session_factory, user_id)
    there = await _get(pg_session_factory, user_id, "/api/openings/pools/pionex/spot/USDT")

    assert here == (200, {**_ZEROS, "total": 1})
    assert there == (200, {**_ZEROS, "total": 1, "skipped": 1, "capital": 1})


async def test_a_pool_that_is_not_the_callers_is_a_404(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    await _world(pg_session_factory)
    stranger, _ = await seeds.user(pg_session_factory, pool=False)

    assert (await _get(pg_session_factory, stranger))[0] == 404
    assert (await _get(pg_session_factory, stranger, "/api/openings/pools/nope/nope/XXX"))[
        0
    ] == 404


async def test_a_request_with_a_forged_assertion_is_a_401(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as api:
        response = await api.get(_PATH, headers=FORGED_HEADERS)

    assert response.status_code == 401
