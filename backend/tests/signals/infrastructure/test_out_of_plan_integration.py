"""A strategy or a subscription past its owner's plan opens nothing; closes keep running
(paid-plans PP.3b, S4), end to end on real PostgreSQL.

Built the way the worker builds it (``main._build_fan_out_signal`` and
``main._build_process_delivery``), reusing the two-subscriber world of the delivery-flow
tests. ``PlanStandingPolicy`` fills ``StrategyPolicySnapshot.strategy_out_of_plan`` and
``_build_process_delivery`` hands ``AllocateCapital`` and ``ProcessDelivery`` their plan
ports; all of it defaults to "within the plan", so a composition root that forgot a wrap
would open past the plan without a word. These tests go through ``_build_process_delivery``,
so they are what pins the wiring.

The production admin is on Free in the database and is today the only user with active
strategies: if the admin's exemption failed, deploying would stop the admin's trading. Each
admin test therefore asserts, first, that the very same rows ARE out of plan for a user who
is not the admin, so a pass cannot be an artifact of a world that never reached the limit.

A symbol wears a different spelling on each side: the alert says ``STXUSDT.P``, the venue
and the ledger say ``STXUSDT``.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from strategy_manager.identity.infrastructure.plan_limits import plan_limits
from strategy_manager.identity.infrastructure.plan_standing import SqlAlchemyPlanStanding
from strategy_manager.safety.infrastructure.models import SafetyEventRow
from strategy_manager.shared.infrastructure.clock import SystemClock
from tests.owner import OWNER_EMAIL, ensure_pool
from tests.signals.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
    seed_strategy,
)
from tests.signals.infrastructure.test_delivery_flow_integration import (
    MARKET,
    Factory,
    World,
    _attempts,
    _continue,
    _fan_out,
    _held,
    _outcome,
    _queued,
    _reservations,
    _run,
    _settle_all,
    _signal,
    _work,
    _world,
)

pytestmark = pytest.mark.integration

_NOT_THE_ADMIN = "nobody-is-the-admin@example.com"
_STRATEGY_EVENT = "OPENING_REFUSED_STRATEGY_OUT_OF_PLAN"
_SUBSCRIPTION_EVENT = "OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN"


def _with_admin(world: World, email: str) -> World:
    """The same world, whose worker reads ``email`` as the admin's."""
    world.settings = world.settings.model_copy(update={"admin_email": email})
    return world


async def _set_created_at(factory: Factory, table: str, row_id: UUID, when: datetime) -> None:
    async with factory() as session:
        await session.execute(
            text(f"UPDATE {table} SET created_at = :t WHERE id = :id"),  # noqa: S608
            {"t": when, "id": row_id},
        )
        await session.commit()


async def _two_older_strategies(world: World) -> None:
    """The author's two OTHER active strategies, both older than the world's: the world's
    own is then the third, past Free's two."""
    for days in (3, 2):
        extra = uuid4()
        await seed_strategy(world.factory, strategy_id=extra, author_id=world.author)
        await _set_created_at(
            world.factory, "strategies", extra, datetime.now(UTC) - timedelta(days=days)
        )


async def _two_older_subscriptions_of_the_other(world: World) -> None:
    """Two more strategies of the author, newer than the world's, which the other user
    subscribed to BEFORE the world's: their subscription to the world's is then the third,
    past Free's two. The author keeps three active strategies, the world's the oldest."""
    from tests.subscriptions.infrastructure import seeds

    async with world.factory() as session:
        pool = await ensure_pool(session, MARKET, user_id=world.other)
        await session.commit()
    for days in (3, 2):
        extra = uuid4()
        await seed_strategy(world.factory, strategy_id=extra, author_id=world.author)
        await _set_created_at(
            world.factory, "strategies", extra, datetime.now(UTC) + timedelta(hours=1)
        )
        await seeds.subscription(
            world.factory,
            world.other,
            extra,
            pool,
            created_at=datetime.now(UTC) - timedelta(days=days),
        )


async def _strategy_out_of_plan_for(world: World, admin_email: str) -> bool:
    settings = world.settings.model_copy(update={"admin_email": admin_email})
    async with world.factory() as session:
        return await SqlAlchemyPlanStanding(
            session, plan_limits(settings), settings.admin_email, SystemClock()
        ).strategy_out_of_plan(world.strategy_id)


async def _subscription_out_of_plan_for(world: World, admin_email: str) -> bool:
    settings = world.settings.model_copy(update={"admin_email": admin_email})
    async with world.factory() as session:
        return await SqlAlchemyPlanStanding(
            session, plan_limits(settings), settings.admin_email, SystemClock()
        ).subscription_out_of_plan(world.other_subscription)


async def _email_of(world: World, user: UUID) -> str:
    async with world.factory() as session:
        return str(
            (
                await session.execute(
                    text("SELECT email FROM users WHERE id = :id"), {"id": user}
                )
            ).scalar_one()
        )


async def _events(world: World, user: UUID) -> list[tuple[str, str, dict[str, str]]]:
    async with world.factory() as session:
        rows = (
            (await session.execute(select(SafetyEventRow).where(SafetyEventRow.user_id == user)))
            .scalars()
            .all()
        )
    return [(row.kind, row.symbol, dict(row.detail)) for row in rows]


async def _reverse(world: World) -> UUID:
    """One subscriber flips the long to short: every delivery, every continuation, then
    the settles."""
    reverse = await _signal(world, position_size="-1", minutes=29)
    await _fan_out(world, reverse)
    queued = await _queued(world, reverse)
    for user, (delivery_id, halves) in queued.items():
        await _work(world, user, delivery_id, halves)
    await _settle_all(world)
    await _continue(world, set())
    await _settle_all(world)
    return reverse


# --- the strategy -------------------------------------------------------------------------


async def test_a_third_active_strategy_of_a_free_author_opens_for_nobody(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = _with_admin(await _world(pg_session_factory), _NOT_THE_ADMIN)
    await _two_older_strategies(world)
    signal_id = await _signal(world, position_size="1", minutes=1)

    queued = await _run(world, signal_id)

    assert await _reservations(world, signal_id) == {}
    for user in (world.author, world.other):
        assert await _attempts(world, user) == []
        assert world.venues[user].orders == []
        assert await _held(world, user) == Decimal("0")
        assert await _outcome(world, queued[user][0]) == ("REJECTED", "STRATEGY_OUT_OF_PLAN")
    # The subscriber is refused for the strategy's standing, recorded as a refusal.
    assert await _events(world, world.other) == [(_STRATEGY_EVENT, "STXUSDT", {})]


async def test_a_strategy_within_the_plan_still_opens_for_both(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    """The control: the author's SECOND strategy is within Free's two."""
    world = _with_admin(await _world(pg_session_factory), _NOT_THE_ADMIN)
    extra = uuid4()
    await seed_strategy(world.factory, strategy_id=extra, author_id=world.author)
    await _set_created_at(
        world.factory, "strategies", extra, datetime.now(UTC) + timedelta(hours=1)
    )
    signal_id = await _signal(world, position_size="1", minutes=1)

    await _run(world, signal_id)

    assert set(await _reservations(world, signal_id)) == {world.author, world.other}
    assert await _events(world, world.other) == []


async def test_a_close_on_a_strategy_out_of_plan_still_executes(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = _with_admin(await _world(pg_session_factory), _NOT_THE_ADMIN)
    await _run(world, await _signal(world, position_size="1", minutes=1))
    assert await _held(world, world.other) == Decimal("100")
    await _two_older_strategies(world)

    queued = await _run(world, await _signal(world, position_size="0", minutes=2))

    assert await _held(world, world.other) == Decimal("0")
    assert await _held(world, world.author) == Decimal("0")
    assert await _outcome(world, queued[world.other][0]) == ("PROCESSED", None)
    assert await _events(world, world.other) == []


async def test_a_reverse_on_a_strategy_out_of_plan_closes_and_refuses_the_new_side(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = _with_admin(await _world(pg_session_factory), _NOT_THE_ADMIN)
    await _run(world, await _signal(world, position_size="1", minutes=1))
    await _two_older_strategies(world)

    reverse = await _reverse(world)

    assert await _held(world, world.other) == Decimal("0")
    assert await _reservations(world, reverse) == {}
    assert [kind for kind, _, _ in await _events(world, world.other)] == [_STRATEGY_EVENT]


# --- the subscription -----------------------------------------------------------------------


async def test_a_third_subscription_to_others_opens_nothing_and_the_author_still_does(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = _with_admin(await _world(pg_session_factory), _NOT_THE_ADMIN)
    await _two_older_subscriptions_of_the_other(world)
    signal_id = await _signal(world, position_size="1", minutes=1)

    queued = await _run(world, signal_id)

    assert set(await _reservations(world, signal_id)) == {world.author}
    assert await _attempts(world, world.other) == []
    assert world.venues[world.other].orders == []
    assert await _held(world, world.other) == Decimal("0")
    assert await _outcome(world, queued[world.other][0]) == ("REJECTED", "SUBSCRIPTION_OUT_OF_PLAN")
    assert await _outcome(world, queued[world.author][0]) == ("PROCESSED", None)
    assert await _events(world, world.other) == [(_SUBSCRIPTION_EVENT, "STXUSDT", {})]
    assert await _events(world, world.author) == []


async def test_a_close_through_a_subscription_out_of_plan_still_executes(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = _with_admin(await _world(pg_session_factory), _NOT_THE_ADMIN)
    await _run(world, await _signal(world, position_size="1", minutes=1))
    assert await _held(world, world.other) == Decimal("100")
    await _two_older_subscriptions_of_the_other(world)
    assert await _subscription_out_of_plan_for(world, _NOT_THE_ADMIN) is True

    queued = await _run(world, await _signal(world, position_size="0", minutes=2))

    assert await _held(world, world.other) == Decimal("0")
    assert await _outcome(world, queued[world.other][0]) == ("PROCESSED", None)
    assert await _events(world, world.other) == []


# --- the admin has no limit -----------------------------------------------------------------


async def test_the_admins_third_strategy_still_opens(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = await _world(pg_session_factory)
    await _two_older_strategies(world)
    # Not vacuous: the same rows ARE out of plan for anyone who is not the admin ...
    assert await _strategy_out_of_plan_for(world, _NOT_THE_ADMIN) is True
    # ... and the author, on Free in the database, is the admin only by the settings.
    _with_admin(world, OWNER_EMAIL)
    signal_id = await _signal(world, position_size="1", minutes=1)

    queued = await _run(world, signal_id)

    assert set(await _reservations(world, signal_id)) == {world.author, world.other}
    assert await _held(world, world.author) == Decimal("500")
    assert await _outcome(world, queued[world.other][0]) == ("PROCESSED", None)
    assert await _outcome(world, queued[world.author][0]) == ("PROCESSED", None)
    assert await _events(world, world.other) == []
    assert await _events(world, world.author) == []


async def test_the_admins_third_subscription_still_opens(
    pg_session_factory: Factory,  # noqa: F811
) -> None:
    world = await _world(pg_session_factory)
    await _two_older_subscriptions_of_the_other(world)
    assert await _subscription_out_of_plan_for(world, _NOT_THE_ADMIN) is True
    _with_admin(world, await _email_of(world, world.other))
    signal_id = await _signal(world, position_size="1", minutes=1)

    queued = await _run(world, signal_id)

    assert set(await _reservations(world, signal_id)) == {world.author, world.other}
    assert await _outcome(world, queued[world.other][0]) == ("PROCESSED", None)
    assert await _events(world, world.other) == []
