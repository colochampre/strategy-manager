"""``SqlAlchemySeatSurvey`` on real PostgreSQL (paid-plans PP.2, D8).

The margin job keeps what it read of the Access seats: per user whether they hold one,
the sign-in Cloudflare reported, and for a seat lost when and why; and the survey as a
whole. A seat is matched to a user by normalized e-mail; a seat of nobody is counted in
the survey and stored for no one.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.identity.domain.access_seats import HeldSeat, SeatLostReason
from strategy_manager.identity.infrastructure.seat_survey import SqlAlchemySeatSurvey
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=10)
SIGNED_IN = NOW - timedelta(days=3)


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("DELETE FROM user_seats"))
        await session.execute(text("DELETE FROM seat_surveys"))
        await session.commit()
    yield pg_session_factory


async def _user(factory: Factory) -> tuple[UUID, str]:
    email = f"seat-{uuid4().hex}@example.com"
    async with factory() as session:
        user_id = await seed_user(session, email)
        await session.commit()
    return user_id, email


def _seat(email: str, sign_in: datetime | None = SIGNED_IN) -> HeldSeat:
    return HeldSeat(seat_uid=f"uid-{uuid4().hex}", email=email, last_sign_in=sign_in)


async def _record(
    factory: Factory,
    at: datetime,
    held: list[HeldSeat],
    lost: dict[str, SeatLostReason] | None = None,
) -> None:
    async with factory() as session:
        await SqlAlchemySeatSurvey(session).record(observed_at=at, held=held, lost=lost or {})
        await session.commit()


async def _stored(factory: Factory, user_id: UUID) -> tuple[Any, ...] | None:
    async with factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT held, last_sign_in, lost_at, lost_reason, observed_at "
                    "FROM user_seats WHERE user_id = :id"
                ),
                {"id": user_id},
            )
        ).one_or_none()
    return None if row is None else tuple(row)


async def _survey(factory: Factory) -> list[tuple[Any, ...]]:
    async with factory() as session:
        rows = await session.execute(text("SELECT id, observed_at, held FROM seat_surveys"))
        return [tuple(row) for row in rows]


async def test_a_held_seat_is_stored_with_the_sign_in_cloudflare_reported(
    factory: Factory,
) -> None:
    user_id, email = await _user(factory)

    await _record(factory, NOW, [_seat(email)])

    assert await _stored(factory, user_id) == (True, SIGNED_IN, None, None, NOW)


async def test_a_seat_never_signed_into_stores_no_sign_in(factory: Factory) -> None:
    user_id, email = await _user(factory)

    await _record(factory, NOW, [_seat(email, None)])

    assert await _stored(factory, user_id) == (True, None, None, None, NOW)


async def test_the_seat_is_matched_to_its_user_without_regard_to_case(factory: Factory) -> None:
    user_id, email = await _user(factory)

    await _record(factory, NOW, [_seat(email.upper())])

    stored = await _stored(factory, user_id)
    assert stored is not None and stored[0] is True


async def test_a_user_with_no_seat_and_no_row_is_stored_as_not_held_with_no_loss(
    factory: Factory,
) -> None:
    user_id, _ = await _user(factory)

    await _record(factory, NOW, [])

    assert await _stored(factory, user_id) == (False, None, None, None, NOW)


@pytest.mark.parametrize("reason", [SeatLostReason.MARGIN, SeatLostReason.EXPIRED])
async def test_a_seat_lost_stores_when_and_why_and_keeps_the_last_sign_in(
    factory: Factory, reason: SeatLostReason
) -> None:
    user_id, email = await _user(factory)
    await _record(factory, NOW, [_seat(email)])

    await _record(factory, LATER, [], {email: reason})

    assert await _stored(factory, user_id) == (False, SIGNED_IN, LATER, reason.value, LATER)


async def test_a_loss_is_kept_while_the_seat_stays_gone(factory: Factory) -> None:
    user_id, email = await _user(factory)
    await _record(factory, NOW, [_seat(email)])
    await _record(factory, LATER, [], {email: SeatLostReason.MARGIN})

    await _record(factory, LATER + timedelta(minutes=10), [])

    assert await _stored(factory, user_id) == (
        False,
        SIGNED_IN,
        LATER,
        "MARGIN",
        LATER + timedelta(minutes=10),
    )


async def test_a_regained_seat_clears_the_loss(factory: Factory) -> None:
    user_id, email = await _user(factory)
    await _record(factory, NOW, [_seat(email)])
    await _record(factory, LATER, [], {email: SeatLostReason.EXPIRED})
    regained = LATER + timedelta(minutes=10)
    new_sign_in = regained - timedelta(minutes=1)

    await _record(factory, regained, [_seat(email, new_sign_in)])

    assert await _stored(factory, user_id) == (True, new_sign_in, None, None, regained)


async def test_the_survey_as_a_whole_is_one_row_that_the_next_run_replaces(
    factory: Factory,
) -> None:
    _, email = await _user(factory)
    await _record(factory, NOW, [_seat(email), _seat("nobody@example.com")])
    assert await _survey(factory) == [(1, NOW, 2)]

    await _record(factory, LATER, [_seat(email)])

    assert await _survey(factory) == [(1, LATER, 1)]


async def test_a_seat_of_nobody_is_counted_and_stored_for_no_user(factory: Factory) -> None:
    await _record(factory, NOW, [_seat("nobody@example.com")])

    async with factory() as session:
        stranger = (
            await session.execute(
                text(
                    "SELECT count(*) FROM user_seats s JOIN users u ON u.id = s.user_id "
                    "WHERE u.email = 'nobody@example.com'"
                )
            )
        ).scalar_one()
    assert stranger == 0
    assert await _survey(factory) == [(1, NOW, 1)]


async def test_a_deleted_account_is_not_given_a_seat_row(factory: Factory) -> None:
    user_id, email = await _user(factory)
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "deleted_at = now() WHERE id = :id"
            ),
            {"id": user_id},
        )
        await session.commit()

    await _record(factory, NOW, [_seat(email)])

    assert await _stored(factory, user_id) is None


async def test_the_previously_held_are_the_users_whose_stored_seat_is_held(
    factory: Factory,
) -> None:
    _, kept = await _user(factory)
    _, gone = await _user(factory)
    await _record(factory, NOW, [_seat(kept), _seat(gone)])
    await _record(factory, LATER, [_seat(kept)], {gone: SeatLostReason.EXPIRED})

    async with factory() as session:
        held = await SqlAlchemySeatSurvey(session).previously_held()

    assert kept in held
    assert gone not in held


async def test_the_plan_ranks_are_zero_for_free_and_a_lapsed_plan_and_above_for_paying(
    factory: Factory,
) -> None:
    _, free = await _user(factory)
    pro_id, pro = await _user(factory)
    premium_id, premium = await _user(factory)
    lapsed_id, lapsed = await _user(factory)
    async with factory() as session:
        for user_id, plan, until in (
            (pro_id, "PRO", NOW + timedelta(days=30)),
            (premium_id, "PREMIUM", NOW + timedelta(days=30)),
            # Past its grace too (seven days): a plan in its grace still counts.
            (lapsed_id, "PRO", NOW - timedelta(days=8)),
        ):
            await session.execute(
                text("UPDATE users SET plan = :plan, plan_until = :until WHERE id = :id"),
                {"plan": plan, "until": until, "id": user_id},
            )
        await session.commit()

    async with factory() as session:
        ranks = await SqlAlchemySeatSurvey(session).plan_ranks(NOW)

    assert ranks[free] == 0
    assert ranks[lapsed] == 0
    assert 0 < ranks[pro] < ranks[premium]
