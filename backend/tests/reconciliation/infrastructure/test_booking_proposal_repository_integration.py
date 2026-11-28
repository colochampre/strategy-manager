"""Tier B: ``SqlAlchemyBookingProposalRepository`` against a real ``alembic
upgrade head`` database (design.md § 3 "``booking_proposals`` -- migration
0023"; § 11 "Rejection semantics and suppression"; spec:
venue-close-booking).

Follows ``test_discrepancy_repository_integration.py``'s own pattern: a
dedicated throwaway database, migrated to head, dropped at teardown. That
file already proves the raw SQL shape of ``booking_proposals``' own
constraints (``test_0023_booking_proposals.py``); this one proves the
REPOSITORY drives them correctly -- the CAS update under real concurrency,
the partial unique index surfacing as a distinguishable outcome rather than
a bare exception, the Decimal<->JSON-string discipline the schema itself
cannot enforce, and the REJECTED-suppression lookup's scale-independent
equality. No fake can prove any of this: a fake
``BookingProposalRepositoryPort`` would only ever prove this file's own
assumptions about Postgres are self-consistent.
"""

import asyncio
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from strategy_manager.reconciliation.application.ports import (
    BookingProposalNotFound,
    BookingProposalRecord,
    NewBookingProposal,
    ProposalShare,
    ProposedFillSnapshot,
)
from strategy_manager.reconciliation.domain.discrepancy import DiscrepancyKind, Observation
from strategy_manager.reconciliation.infrastructure.booking_proposal_repository import (
    SqlAlchemyBookingProposalRepository,
)
from strategy_manager.reconciliation.infrastructure.models import BookingProposalRow
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.domain.errors import InvariantViolation
from tests.owner import OWNER_ID, ensure_pool, seed_other_user, seed_owner, seed_reservation_row
from tests.pg_drop import drop_database_if_exists

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[3]
_DB_NAME = "strategy_manager_test_booking_proposal_repo"

_POOL = ("pionex", "spot", "USDT")
NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)


def _maintenance_dsn(dev_url: str) -> str:
    dsn = dev_url.replace("postgresql+asyncpg://", "postgresql://")
    return re.sub(r"/[^/?]+(\?.*)?$", r"/postgres\1", dsn)


def _database_url(dev_url: str, name: str) -> str:
    return re.sub(r"/[^/?]+(\?.*)?$", rf"/{name}\1", dev_url)


async def _create_database(maintenance_dsn: str, name: str) -> None:
    conn = await asyncpg.connect(maintenance_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


def _run_alembic(database_url: str, *args: str) -> None:
    """Runs an alembic subcommand in a subprocess so alembic's own
    ``asyncio.run`` never collides with the test's already-running loop."""

    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_BACKEND_DIR),
        env={**os.environ, "DATABASE_URL": database_url},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    dev_url = get_settings().database_url
    maintenance_dsn = _maintenance_dsn(dev_url)
    url = _database_url(dev_url, _DB_NAME)

    asyncio.run(drop_database_if_exists(maintenance_dsn, _DB_NAME))
    asyncio.run(_create_database(maintenance_dsn, _DB_NAME))
    _run_alembic(url, "upgrade", "head")

    yield url

    asyncio.run(drop_database_if_exists(maintenance_dsn, _DB_NAME))


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, pool_pre_ping=True)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture(autouse=True)
async def _clean_tables(engine: AsyncEngine) -> AsyncIterator[None]:
    yield
    async with engine.begin() as conn:
        # ONLY booking_proposals: nothing FKs into it, so no CASCADE is
        # needed. ``reconciliation_discrepancies``/``reservations``/
        # ``signals``/``strategies`` are deliberately left alone -- every
        # ``_seed_discrepancy`` call uses a fresh random id and a
        # randomised symbol, so they never collide across tests, and a
        # CASCADE-ing TRUNCATE of ``reservations`` reaches the
        # append-only ``ledger_entries`` table (CLAUDE.md rule 6) and is
        # refused by its own trigger. ``list_pending``/``has_matching_rejection``
        # read across the whole table unscoped, so booking_proposals is
        # the one table that DOES need clearing between tests.
        # CASCADE reaches ``booking_proposal_shares`` (migration 0049) and nothing else.
        await conn.execute(text("TRUNCATE booking_proposals CASCADE"))


async def _seed_discrepancy(
    session: AsyncSession,
    user_id: UUID = OWNER_ID,
    symbol: str | None = None,
) -> tuple[UUID, UUID, UUID]:
    """Seeds a strategy + signal + reservation (the allocation) and a
    CONFIRMED ``reconciliation_discrepancies`` row, returning
    ``(discrepancy_id, strategy_id, allocation_id)``. Mirrors
    ``test_0023_booking_proposals.py``'s own ``_seed_discrepancy`` --
    proven fixture shape, adapted to an ``AsyncSession`` rather than a bare
    ``AsyncConnection``.

    Each call uses a freshly randomised symbol: ``ux_reconciliation_open_per_symbol``
    permits at most one OPEN discrepancy per pool+symbol, and several tests
    in this module share one throwaway database."""

    strategy_id, signal_id, allocation_id, discrepancy_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    scan_id = uuid4()
    symbol = symbol or f"STX{uuid4().hex[:10].upper()}USDT.P"
    author = user_id
    if user_id == OWNER_ID:
        await seed_owner(session)
    await session.execute(
        text(
            "INSERT INTO strategies "
            "(id, name, exchange, venue, settlement_currency, enabled, fill_mode, author_id, "
            "webhook_secret_hash, webhook_secret_last4) "
            "VALUES (:id, :name, :exchange, :venue, :settlement_currency, true, 'PARTIAL', "
            ":author, 'fixture', 'fxtr')"
        ),
        {
            "id": strategy_id,
            "name": f"strategy-{strategy_id}",
            "exchange": _POOL[0],
            "venue": _POOL[1],
            "settlement_currency": _POOL[2],
            "author": author,
        },
    )
    await session.execute(
        text(
            "INSERT INTO signals "
            "(id, strategy_id, idempotency_key, raw_payload, action, contracts, "
            "position_size, price, symbol, signal_type) "
            "VALUES (:id, :strategy_id, :idempotency_key, '{}', 'sell', 1, 1, 1, "
            ":symbol, :signal_type)"
        ),
        {
            "id": signal_id,
            "strategy_id": strategy_id,
            "idempotency_key": f"k-{signal_id}",
            "signal_type": str(strategy_id),
            "symbol": symbol,
        },
    )
    # The author's reservation in the author's pool (migration 0030).
    # (and the delivery it serves, since migration 0032).
    pool_id = await seed_reservation_row(
        session,
        reservation_id=allocation_id,
        strategy_id=strategy_id,
        signal_id=signal_id,
        market=_POOL,
        amount=Decimal("100"),
        status="FILLED",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        user_id=author,
    )
    await session.execute(
        text(
            "INSERT INTO reconciliation_discrepancies "
            "(id, user_id, pool_id, exchange, venue, settlement_currency, symbol, kind, "
            "venue_net_base, ledger_net_base, status, confirmed_at, "
            "first_scan_id, last_scan_id) "
            "VALUES (:id, :user_id, :pool_id, :exchange, :venue, :settlement_currency, "
            ":symbol, 'ATTRIBUTABLE_FULL_CLOSE', 0, 0.5, 'CONFIRMED', now(), "
            ":scan_id, :scan_id)"
        ),
        {
            "id": discrepancy_id,
            "user_id": author,
            "pool_id": pool_id,
            "scan_id": scan_id,
            "symbol": symbol,
            "exchange": _POOL[0],
            "venue": _POOL[1],
            "settlement_currency": _POOL[2],
        },
    )
    await session.commit()
    return discrepancy_id, strategy_id, allocation_id


def _fill(**overrides: object) -> ProposedFillSnapshot:
    defaults: dict[str, object] = {
        "exchange_fill_id": "1001",
        "exchange_order_id": "5001",
        "side": "SELL",
        "quantity": Decimal("0.5"),
        "price": Decimal("142.37"),
        "fee": Decimal("0.03913"),
        "fee_currency": "USDT",
        "filled_at": NOW,
    }
    defaults.update(overrides)
    return ProposedFillSnapshot(**defaults)  # type: ignore[arg-type]


def _proposal(
    *,
    discrepancy_id: UUID,
    strategy_id: UUID,
    allocation_id: UUID,
    job_id: UUID | None = None,
    **overrides: object,
) -> NewBookingProposal:
    defaults: dict[str, object] = {
        "user_id": OWNER_ID,
        "discrepancy_id": discrepancy_id,
        "exchange": _POOL[0],
        "venue": _POOL[1],
        "settlement_currency": _POOL[2],
        # The MARKET KEY (design.md § 13), never a venue spelling -- this
        # repository does no symbol normalisation of its own, so there is
        # no boundary here to cross-spell.
        "symbol": "STXUSDT.P",
        "kind": DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
        "allocation_id": allocation_id,
        "strategy_id": strategy_id,
        "side": "SELL",
        "quantity": Decimal("0.5"),
        "observed_venue_net_base": Decimal("0"),
        "observed_ledger_net_base": Decimal("0.5"),
        "observed_allocation_ids": [allocation_id],
        "fills": [_fill()],
        "client_order_id": f"vnu:pionex:{uuid4()}",
        "expires_at": NOW + timedelta(hours=24),
        "prepared_by_job_id": job_id if job_id is not None else uuid4(),
    }
    defaults.update(overrides)
    return NewBookingProposal(**defaults)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# insert -- the frozen-column write, and its one distinguishable outcome
# --------------------------------------------------------------------------


async def test_insert_writes_every_frozen_column_byte_identical(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        proposal = _proposal(
            discrepancy_id=discrepancy_id, strategy_id=strategy_id, allocation_id=allocation_id
        )
        record = await repo.insert(proposal)
        await session.commit()

    assert record is not None
    assert isinstance(record, BookingProposalRecord)
    assert record.discrepancy_id == discrepancy_id
    assert record.kind is DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE
    assert record.side == "SELL"
    assert record.quantity == Decimal("0.5")
    assert record.observed_allocation_ids == (allocation_id,)
    assert record.client_order_id == proposal.client_order_id
    assert record.state == "PENDING"
    assert record.decided_at is None
    assert record.execution_attempt_id is None
    assert len(record.fills) == 1
    fill = record.fills[0]
    assert fill.exchange_fill_id == "1001"
    assert fill.exchange_order_id == "5001"
    assert fill.side == "SELL"
    assert fill.quantity == Decimal("0.5")
    assert fill.price == Decimal("142.37")
    assert fill.fee == Decimal("0.03913")
    assert fill.fee_currency == "USDT"
    assert fill.filled_at == NOW


async def test_insert_second_pending_proposal_for_same_discrepancy_returns_none(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The partial unique index ``ux_booking_proposals_pending_per_discrepancy``,
    driven by the repository: a second PENDING proposal for the same
    discrepancy writes nothing and surfaces as ``None``, never an
    unhandled ``IntegrityError`` -- distinguished by CONSTRAINT NAME."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        first = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert first is not None

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        second = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        # Nothing raised: the collision is a returned outcome. The session
        # must still be usable afterwards -- proving the SAVEPOINT, not the
        # whole transaction, absorbed the aborted INSERT.
        pending = await repo.list_pending(limit=10)
        await session.commit()

    assert second is None
    assert [record.id for record in pending] == [first.id]


async def test_insert_of_an_unrelated_integrity_violation_propagates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Only the ONE named collision is swallowed. A CHECK violation (here:
    ``ck_booking_proposals_quantity_positive``) is a bug and must still
    raise, never be silently folded into "already pending"."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        with pytest.raises(IntegrityError):
            await repo.insert(
                _proposal(
                    discrepancy_id=discrepancy_id,
                    strategy_id=strategy_id,
                    allocation_id=allocation_id,
                    quantity=Decimal("0"),
                )
            )


# --------------------------------------------------------------------------
# fills JSONB -- Decimal precision as a JSON STRING, never a JSON number
# --------------------------------------------------------------------------


async def test_fills_precision_survives_as_json_strings_not_numbers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """A value a float would silently corrupt, round-tripped exactly --
    and, directly against Postgres, proven to be stored as a JSON STRING
    (``jsonb_typeof(... ) = 'string'``), which is the only thing the
    schema itself cannot enforce (migration 0023's own self-audit)."""

    precise = Decimal("0.100000000000000001")
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        record = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                fills=[_fill(quantity=precise, price=precise, fee=precise)],
            )
        )
        await session.commit()
        assert record is not None

        row = (
            await session.execute(
                text(
                    "SELECT jsonb_typeof(fills->0->'quantity') AS q_type, "
                    "jsonb_typeof(fills->0->'price') AS p_type, "
                    "jsonb_typeof(fills->0->'fee') AS f_type "
                    "FROM booking_proposals WHERE id = :id"
                ),
                {"id": record.id},
            )
        ).mappings().one()

    assert row["q_type"] == "string"
    assert row["p_type"] == "string"
    assert row["f_type"] == "string"
    fill = record.fills[0]
    assert fill.quantity == precise
    assert fill.price == precise
    assert fill.fee == precise


# --------------------------------------------------------------------------
# get_for_update
# --------------------------------------------------------------------------


async def test_get_for_update_returns_the_row(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert inserted is not None

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        locked = await repo.get_for_update(inserted.id)
        await session.commit()

    assert locked.id == inserted.id
    assert locked.state == "PENDING"


async def test_get_for_update_reads_fresh_when_the_session_already_holds_the_row(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """cd.f12: a session that already loaded the row keeps it in its identity
    map; the locked re-read must still return what the database holds NOW, or
    the check under the lock would be checking nothing."""
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert inserted is not None

    async with session_factory() as reader, session_factory() as other:
        # Held by name: the identity map only keeps a row while it is referenced.
        held = await reader.get(BookingProposalRow, inserted.id)
        assert held is not None and held.state == "PENDING"

        await SqlAlchemyBookingProposalRepository(other).mark_state(
            OWNER_ID, inserted.id, "REJECTED", NOW, decided_by="other", decision_reason="decided"
        )
        await other.commit()

        locked = await SqlAlchemyBookingProposalRepository(reader).get_for_update(
            inserted.id
        )
        await reader.commit()

    assert locked.state == "REJECTED"


async def test_get_for_update_of_an_unknown_id_raises(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        # A port-level error, not SQLAlchemy's NoResultFound: the router maps
        # exactly this to 404, so a NoResultFound raised anywhere deeper can
        # never be disguised as "no such proposal".
        with pytest.raises(BookingProposalNotFound):
            await repo.get_for_update(uuid4())


# --------------------------------------------------------------------------
# mark_state -- the repository's ONLY update, and its CAS return value
# --------------------------------------------------------------------------


async def test_mark_state_transitions_pending_to_rejected_and_returns_true(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert inserted is not None

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        changed = await repo.mark_state(
            OWNER_ID,
            inserted.id,
            "REJECTED",
            NOW,
            decided_by="owner",
            decision_reason="not real, ignore",
        )
        await session.commit()

    assert changed is True

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        record = await repo.get_for_update(inserted.id)
        await session.commit()

    assert record.state == "REJECTED"
    assert record.decided_at == NOW
    assert record.decided_by == "owner"
    assert record.decision_reason == "not real, ignore"


async def test_mark_state_a_second_time_returns_false_and_does_not_overwrite(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The CAS, proven sequentially (the concurrency test below proves it
    under a real race): once a proposal is no longer PENDING, a second
    ``mark_state`` call changes zero rows and must say so."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert inserted is not None

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        first = await repo.mark_state(
            OWNER_ID, inserted.id, "REJECTED", NOW, decided_by="owner", decision_reason="first"
        )
        await session.commit()
    assert first is True

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        second = await repo.mark_state(
            OWNER_ID,
            inserted.id,
            "REJECTED",
            NOW + timedelta(minutes=1),
            decided_by="someone-else",
            decision_reason="second, must not apply",
        )
        await session.commit()
    assert second is False

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        record = await repo.get_for_update(inserted.id)
        await session.commit()

    assert record.decision_reason == "first"
    assert record.decided_by == "owner"
    assert record.decided_at == NOW


async def test_mark_state_to_approved_with_no_execution_attempt_is_permitted_by_the_check(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``ck_booking_proposals_execution_attempt_only_approved`` is a
    one-way implication (``state = 'APPROVED' OR execution_attempt_id IS
    NULL``): APPROVED with a still-NULL id is schema-legal. This exercises
    the repository's own APPROVED write path without needing a real
    ``execution_attempts`` row, which Unit 6a's ``ApproveBooking`` owns."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert inserted is not None

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        changed = await repo.mark_state(OWNER_ID, inserted.id, "APPROVED", NOW)
        await session.commit()

    assert changed is True


# --------------------------------------------------------------------------
# The FOR UPDATE CAS under a real race -- the load-bearing test
# --------------------------------------------------------------------------


async def test_concurrent_decisions_the_second_transaction_sees_non_pending_and_writes_nothing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Two genuinely separate sessions race to decide the SAME proposal.
    Without ``SELECT ... FOR UPDATE`` preceding the CAS, both could read
    PENDING before either commits and both would report ``True`` --
    exactly the bug this repository exists to make impossible."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
    assert inserted is not None
    proposal_id = inserted.id

    barrier = asyncio.Event()

    async def decide(reason: str) -> bool:
        async with session_factory() as session:
            repo = SqlAlchemyBookingProposalRepository(session)
            await barrier.wait()
            await repo.get_for_update(proposal_id)
            changed = await repo.mark_state(
                OWNER_ID,
                proposal_id,
                "REJECTED",
                NOW,
                decided_by="race",
                decision_reason=reason,
            )
            await session.commit()
            return changed

    tasks = [asyncio.create_task(decide(f"racer-{i}")) for i in range(2)]
    await asyncio.sleep(0)  # let both tasks reach the barrier before releasing it
    barrier.set()
    results = await asyncio.gather(*tasks)

    assert sorted(results) == [False, True]

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        record = await repo.get_for_update(proposal_id)
        await session.commit()
    assert record.state == "REJECTED"
    # Exactly one racer's reason won -- the loser's write never happened.
    assert record.decision_reason in {"racer-0", "racer-1"}


# --------------------------------------------------------------------------
# list_pending
# --------------------------------------------------------------------------


async def test_list_pending_excludes_decided_rows_and_orders_by_expiry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        d1, s1, a1 = await _seed_discrepancy(session)
        d2, s2, a2 = await _seed_discrepancy(session)
        d3, s3, a3 = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)

        soon = await repo.insert(
            _proposal(
                discrepancy_id=d1,
                strategy_id=s1,
                allocation_id=a1,
                expires_at=NOW + timedelta(hours=1),
            )
        )
        later = await repo.insert(
            _proposal(
                discrepancy_id=d2,
                strategy_id=s2,
                allocation_id=a2,
                expires_at=NOW + timedelta(hours=5),
            )
        )
        decided = await repo.insert(
            _proposal(
                discrepancy_id=d3,
                strategy_id=s3,
                allocation_id=a3,
                expires_at=NOW + timedelta(hours=2),
            )
        )
        await session.commit()
        assert soon is not None
        assert later is not None
        assert decided is not None

        await repo.mark_state(OWNER_ID, decided.id, "REJECTED", NOW, decision_reason="not real")
        await session.commit()

        pending = await repo.list_pending(limit=10)

    assert [record.id for record in pending] == [soon.id, later.id]


# --------------------------------------------------------------------------
# has_matching_rejection -- design.md § 11's suppression lookup
# --------------------------------------------------------------------------


async def test_has_matching_rejection_true_for_the_identical_observation_triple(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                observed_venue_net_base=Decimal("2.5"),
                observed_ledger_net_base=Decimal("0"),
            )
        )
        await session.commit()
        assert inserted is not None
        await repo.mark_state(OWNER_ID, inserted.id, "REJECTED", NOW, decision_reason="not real")
        await session.commit()

        # Scale-independent Decimal VALUE equality, proven against real
        # Postgres: the column is Numeric(38,18), so the stored value is
        # padded to 18 decimal places, yet an unpadded Decimal("2.5") still
        # matches it -- true numeric equality, never string equality.
        suppressed = await repo.has_matching_rejection(
            OWNER_ID,
            discrepancy_id,
            Observation(
                kind=DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
                venue_net_base=Decimal("2.5"),
                ledger_net_base=Decimal("0"),
            ),
        )

    assert suppressed is True


async def test_has_matching_rejection_false_when_the_observation_moved(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """design.md § 11: if the disagreement moves, the triple differs and a
    fresh proposal must be allowed -- suppression must not over-match."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                observed_venue_net_base=Decimal("2.5"),
                observed_ledger_net_base=Decimal("0"),
            )
        )
        await session.commit()
        assert inserted is not None
        await repo.mark_state(OWNER_ID, inserted.id, "REJECTED", NOW, decision_reason="not real")
        await session.commit()

        suppressed = await repo.has_matching_rejection(
            OWNER_ID,
            discrepancy_id,
            Observation(
                kind=DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
                venue_net_base=Decimal("3.1"),
                ledger_net_base=Decimal("0"),
            ),
        )

    assert suppressed is False


async def test_has_matching_rejection_false_when_the_proposal_is_still_pending(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The suppression lookup reads REJECTED specifically -- a still-PENDING
    proposal (already blocking a fresh one via the partial unique index)
    must not also match here."""

    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        inserted = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
                observed_venue_net_base=Decimal("2.5"),
                observed_ledger_net_base=Decimal("0"),
            )
        )
        await session.commit()
        assert inserted is not None

        suppressed = await repo.has_matching_rejection(
            OWNER_ID,
            discrepancy_id,
            Observation(
                kind=DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
                venue_net_base=Decimal("2.5"),
                ledger_net_base=Decimal("0"),
            ),
        )

    assert suppressed is False


# --------------------------------------------------------------------------
# expire_pending
# --------------------------------------------------------------------------


async def test_expire_pending_marks_only_overdue_pending_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        d1, s1, a1 = await _seed_discrepancy(session)
        d2, s2, a2 = await _seed_discrepancy(session)
        d3, s3, a3 = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)

        overdue = await repo.insert(
            _proposal(
                discrepancy_id=d1,
                strategy_id=s1,
                allocation_id=a1,
                expires_at=NOW - timedelta(seconds=1),
            )
        )
        not_yet = await repo.insert(
            _proposal(
                discrepancy_id=d2,
                strategy_id=s2,
                allocation_id=a2,
                expires_at=NOW + timedelta(hours=1),
            )
        )
        already_rejected = await repo.insert(
            _proposal(
                discrepancy_id=d3,
                strategy_id=s3,
                allocation_id=a3,
                expires_at=NOW - timedelta(seconds=1),
            )
        )
        await session.commit()
        assert overdue is not None
        assert not_yet is not None
        assert already_rejected is not None

        await repo.mark_state(
            OWNER_ID, already_rejected.id, "REJECTED", NOW, decision_reason="not real"
        )
        await session.commit()

        expired_count = await repo.expire_pending(NOW)
        await session.commit()

        overdue_record = await repo.get_for_update(overdue.id)
        not_yet_record = await repo.get_for_update(not_yet.id)
        rejected_record = await repo.get_for_update(already_rejected.id)
        await session.commit()

    assert expired_count == 1
    assert overdue_record.state == "EXPIRED"
    assert overdue_record.decided_at == NOW
    assert not_yet_record.state == "PENDING"
    # Already-decided rows are untouched even though they are also overdue.
    assert rejected_record.state == "REJECTED"


# --- Naive datetimes are refused, never coerced --------------------------------
#
# A timezone-naive datetime reaching a TIMESTAMPTZ column is silently read in
# the session's timezone: a wrong but plausible decided_at or expires_at, with
# no error anywhere. Every clock in this system is timezone-aware, so a naive
# value can only be a bug, and the repository refuses it before any write.

_NAIVE = datetime(2026, 9, 23, 12, 0, 0)


async def test_insert_refuses_a_naive_expires_at(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        proposal = _proposal(
            discrepancy_id=uuid4(), strategy_id=uuid4(), allocation_id=uuid4(),
            expires_at=_NAIVE,
        )
        with pytest.raises(ValueError, match="expires_at"):
            await SqlAlchemyBookingProposalRepository(session).insert(proposal)


async def test_insert_refuses_a_naive_fill_timestamp(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        proposal = _proposal(
            discrepancy_id=uuid4(), strategy_id=uuid4(), allocation_id=uuid4(),
            fills=[_fill(filled_at=_NAIVE)],
        )
        with pytest.raises(ValueError, match="filled_at"):
            await SqlAlchemyBookingProposalRepository(session).insert(proposal)


async def test_mark_state_refuses_a_naive_decision_time(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        with pytest.raises(ValueError, match="decided_at"):
            await SqlAlchemyBookingProposalRepository(session).mark_state(
                OWNER_ID, uuid4(), "REJECTED", _NAIVE, decision_reason="not mine"
            )


async def test_expire_pending_refuses_a_naive_now(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        with pytest.raises(ValueError, match="now"):
            await SqlAlchemyBookingProposalRepository(session).expire_pending(_NAIVE)


# --------------------------------------------------------------------------
# PR 15: approved_observations and count_pending (owner decision 66, 2026-10-16)
# --------------------------------------------------------------------------


async def _insert_in_state(
    session: AsyncSession,
    repo: SqlAlchemyBookingProposalRepository,
    seed: tuple[UUID, UUID, UUID],
    state: str,
    **overrides: object,
) -> None:
    """Inserts a proposal and moves it to ``state`` through ``mark_state``
    (the only writer), leaving PENDING when ``state`` is PENDING."""
    discrepancy_id, strategy_id, allocation_id = seed
    record = await repo.insert(
        _proposal(
            discrepancy_id=discrepancy_id,
            strategy_id=strategy_id,
            allocation_id=allocation_id,
            **overrides,
        )
    )
    assert record is not None
    if state != "PENDING":
        assert await repo.mark_state(
            OWNER_ID, record.id, state, NOW, decided_by="t", decision_reason="reason"
        )
    await session.commit()


async def test_approved_observations_returns_only_approved_rows_per_discrepancy(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        mixed = await _seed_discrepancy(session)
        other = await _seed_discrepancy(session)
        pending_only = await _seed_discrepancy(session)
        for state in ("REJECTED", "EXPIRED", "SUPERSEDED"):
            await _insert_in_state(session, repo, mixed, state)
        await _insert_in_state(
            session,
            repo,
            mixed,
            "APPROVED",
            observed_venue_net_base=Decimal("0.10"),
            observed_ledger_net_base=Decimal("0.50"),
        )
        await _insert_in_state(session, repo, mixed, "PENDING")
        await _insert_in_state(session, repo, other, "APPROVED")
        await _insert_in_state(session, repo, pending_only, "PENDING")

        answer = await repo.approved_observations([mixed[0], pending_only[0]])

    assert answer == {
        mixed[0]: [
            Observation(
                DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE, Decimal("0.10"), Decimal("0.50")
            )
        ]
    }, "one APPROVED row of the asked discrepancy; none for a PENDING-only one or an unasked one"


async def test_approved_observations_of_an_empty_set_is_empty_and_runs_no_statement(
    session_factory: async_sessionmaker[AsyncSession], engine: AsyncEngine
) -> None:
    from sqlalchemy import event

    statements: list[str] = []

    def _record(conn: object, cursor: object, statement: str, *args: object) -> None:
        statements.append(statement)

    async with session_factory() as session:
        event.listen(engine.sync_engine, "before_cursor_execute", _record)
        try:
            answer = await SqlAlchemyBookingProposalRepository(session).approved_observations([])
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _record)

    assert answer == {}
    assert statements == []


async def test_approved_observations_is_one_statement_for_several_ids(
    session_factory: async_sessionmaker[AsyncSession], engine: AsyncEngine
) -> None:
    from sqlalchemy import event

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        seeds = [await _seed_discrepancy(session) for _ in range(3)]
        for seed in seeds:
            await _insert_in_state(session, repo, seed, "APPROVED")

        statements: list[str] = []

        def _record(conn: object, cursor: object, statement: str, *args: object) -> None:
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _record)
        try:
            answer = await repo.approved_observations([seed[0] for seed in seeds])
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _record)

    assert set(answer) == {seed[0] for seed in seeds}
    assert len(statements) == 1


async def test_count_pending_counts_only_pending_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        assert await repo.count_pending() == 0
        for state in ("PENDING", "PENDING", "APPROVED", "REJECTED", "EXPIRED", "SUPERSEDED"):
            await _insert_in_state(session, repo, await _seed_discrepancy(session), state)

        assert await repo.count_pending() == 2


# --------------------------------------------------------------------------
# Multi-user ownership (migration 0030; design AD8)
# --------------------------------------------------------------------------


async def _a_proposal_of_each_user_on_the_same_market_and_symbol(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[UUID, BookingProposalRecord, BookingProposalRecord]:
    """The owner and a second user, each with a CONFIRMED discrepancy and a
    PENDING proposal on the same market and the same symbol. Returns the second
    user's id, then the owner's proposal and the second user's."""
    symbol = f"SHR{uuid4().hex[:8].upper()}USDT.P"
    async with session_factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    records: list[BookingProposalRecord] = []
    for user_id in (OWNER_ID, other):
        async with session_factory() as session:
            discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(
                session, user_id, symbol=symbol
            )
            inserted = await SqlAlchemyBookingProposalRepository(session).insert(
                _proposal(
                    user_id=user_id,
                    discrepancy_id=discrepancy_id,
                    strategy_id=strategy_id,
                    allocation_id=allocation_id,
                    symbol=symbol,
                    observed_venue_net_base=Decimal("2.5"),
                    observed_ledger_net_base=Decimal("0"),
                )
            )
            await session.commit()
        assert inserted is not None
        records.append(inserted)
    return other, records[0], records[1]


async def test_insert_stamps_the_proposals_user_and_that_users_pool(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    other, owners, theirs = await _a_proposal_of_each_user_on_the_same_market_and_symbol(
        session_factory
    )

    assert owners.user_id == OWNER_ID
    assert theirs.user_id == other
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT p.user_id, p.pool_id, c.user_id AS pool_user "
                    "FROM booking_proposals p JOIN capital_pools c ON c.id = p.pool_id"
                )
            )
        ).all()
    assert len(rows) == 2
    assert all(row.user_id == row.pool_user for row in rows)


async def test_insert_for_a_user_without_a_pool_there_is_refused(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        stranger = await seed_other_user(session)
        await session.commit()
        with pytest.raises(InvariantViolation, match="has no pool"):
            await SqlAlchemyBookingProposalRepository(session).insert(
                _proposal(
                    user_id=stranger,
                    discrepancy_id=discrepancy_id,
                    strategy_id=strategy_id,
                    allocation_id=allocation_id,
                )
            )


async def test_the_database_refuses_a_proposal_in_another_users_pool(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``fk_booking_proposals_capital_pool`` is ``(pool_id, user_id)``: even a
    write that bypasses the repository cannot put one user's proposal in
    another's pool."""
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        owners_pool = await ensure_pool(session, _POOL)
        stranger = await seed_other_user(session)
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(IntegrityError, match="fk_booking_proposals_capital_pool"):
            await session.execute(
                text(
                    "INSERT INTO booking_proposals "
                    "(user_id, pool_id, discrepancy_id, exchange, venue, settlement_currency, "
                    "symbol, kind, allocation_id, strategy_id, side, quantity, "
                    "observed_venue_net_base, observed_ledger_net_base, "
                    "observed_allocation_ids, fills, client_order_id, expires_at, "
                    "prepared_by_job_id) "
                    "VALUES (:user_id, :pool_id, :discrepancy_id, 'pionex', 'spot', 'USDT', "
                    "'XUSDT.P', 'ATTRIBUTABLE_FULL_CLOSE', :allocation_id, :strategy_id, "
                    "'SELL', 1, 0, 1, ARRAY[:allocation_id]::uuid[], '[{}]'::jsonb, :coid, "
                    "now() + interval '1 day', :job)"
                ),
                {
                    "user_id": stranger,
                    "pool_id": owners_pool,
                    "discrepancy_id": discrepancy_id,
                    "allocation_id": allocation_id,
                    "strategy_id": strategy_id,
                    "coid": f"vnu:{uuid4()}",
                    "job": uuid4(),
                },
            )


async def test_mark_state_changes_only_the_given_users_proposal(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, owners, theirs = await _a_proposal_of_each_user_on_the_same_market_and_symbol(
        session_factory
    )

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        # The owner naming the second user's proposal changes nothing.
        crossed = await repo.mark_state(
            OWNER_ID, theirs.id, "REJECTED", NOW, decision_reason="not real"
        )
        own = await repo.mark_state(
            OWNER_ID, owners.id, "REJECTED", NOW, decision_reason="not real"
        )
        await session.commit()

    assert crossed is False
    assert own is True
    async with session_factory() as session:
        states = dict(
            (await session.execute(text("SELECT id, state FROM booking_proposals"))).all()
        )
    assert states[theirs.id] == "PENDING"
    assert states[owners.id] == "REJECTED"


async def test_has_matching_rejection_sees_only_the_given_users_rejection(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    other, owners, theirs = await _a_proposal_of_each_user_on_the_same_market_and_symbol(
        session_factory
    )
    observation = Observation(
        kind=DiscrepancyKind.ATTRIBUTABLE_FULL_CLOSE,
        venue_net_base=Decimal("2.5"),
        ledger_net_base=Decimal("0"),
    )
    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        assert await repo.mark_state(
            OWNER_ID, owners.id, "REJECTED", NOW, decision_reason="not real"
        )
        await session.commit()

        assert await repo.has_matching_rejection(OWNER_ID, owners.discrepancy_id, observation)
        # The second user holds no rejection for that discrepancy, and the
        # owner's does not suppress theirs.
        assert not await repo.has_matching_rejection(other, owners.discrepancy_id, observation)
        assert not await repo.has_matching_rejection(other, theirs.discrepancy_id, observation)


# --------------------------------------------------------------------------
# A close shared by several allocations (manual-trading MT.3)
# --------------------------------------------------------------------------


async def _two_allocations(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[UUID, tuple[UUID, UUID], tuple[UUID, UUID]]:
    """A discrepancy and two allocations of two strategies, ordered by allocation id:
    ``(discrepancy, (first allocation, second allocation), (their strategies))``."""

    async with session_factory() as session:
        discrepancy_id, strategy_a, allocation_a = await _seed_discrepancy(session)
        _, strategy_b, allocation_b = await _seed_discrepancy(session)
    ordered = sorted([(allocation_a, strategy_a), (allocation_b, strategy_b)])
    return (
        discrepancy_id,
        (ordered[0][0], ordered[1][0]),
        (ordered[0][1], ordered[1][1]),
    )


def _shared_proposal(
    discrepancy_id: UUID,
    allocations: tuple[UUID, UUID],
    strategies: tuple[UUID, UUID],
    **overrides: object,
) -> NewBookingProposal:
    first, second = allocations
    defaults: dict[str, object] = {
        "quantity": Decimal("0.9"),
        "observed_ledger_net_base": Decimal("0.9"),
        "observed_allocation_ids": [first, second],
        "fills": [
            _fill(exchange_fill_id="F1", quantity=Decimal("0.5"), fee=Decimal("0.04")),
            _fill(
                exchange_fill_id="F2",
                exchange_order_id="5002",
                quantity=Decimal("0.4"),
                fee=Decimal("0.06"),
                filled_at=NOW + timedelta(seconds=1),
            ),
        ],
        "shares": [
            ProposalShare(first, strategies[0], "F1", Decimal("0.2"), Decimal("0.01")),
            ProposalShare(first, strategies[0], "F2", Decimal("0.1"), Decimal("0.02")),
            ProposalShare(second, strategies[1], "F1", Decimal("0.3"), Decimal("0.03")),
            ProposalShare(second, strategies[1], "F2", Decimal("0.3"), Decimal("0.04")),
        ],
    }
    defaults.update(overrides)
    return _proposal(
        discrepancy_id=discrepancy_id,
        strategy_id=strategies[0],
        allocation_id=first,
        **defaults,
    )


async def test_a_shared_proposal_is_written_with_its_shares_and_read_back_with_them(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    discrepancy_id, allocations, strategies = await _two_allocations(session_factory)
    proposal = _shared_proposal(discrepancy_id, allocations, strategies)

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        record = await repo.insert(proposal)
        await session.commit()
    assert record is not None
    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        locked = await repo.get_for_update(record.id)
        listed = [p for p in await repo.list_pending() if p.id == record.id]

    expected = tuple(
        sorted(proposal.shares, key=lambda s: (str(s.allocation_id), s.exchange_fill_id))
    )
    for read in (record, locked, listed[0]):
        assert read.is_shared
        assert read.allocation_id == allocations[0]
        assert read.strategy_id == strategies[0]
        assert read.observed_allocation_ids == allocations
        assert read.shares == expected


async def test_a_proposal_of_one_allocation_has_no_shares(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        discrepancy_id, strategy_id, allocation_id = await _seed_discrepancy(session)
        repo = SqlAlchemyBookingProposalRepository(session)
        record = await repo.insert(
            _proposal(
                discrepancy_id=discrepancy_id,
                strategy_id=strategy_id,
                allocation_id=allocation_id,
            )
        )
        await session.commit()
        assert record is not None
        locked = await repo.get_for_update(record.id)

    assert record.shares == () and not record.is_shared
    assert locked.shares == ()


async def test_the_shares_must_name_exactly_the_observed_allocations(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    discrepancy_id, allocations, strategies = await _two_allocations(session_factory)
    first, second = allocations
    only_first = [
        ProposalShare(first, strategies[0], "F1", Decimal("0.5"), Decimal("0")),
        ProposalShare(first, strategies[0], "F2", Decimal("0.4"), Decimal("0")),
    ]
    stranger = uuid4()
    with_stranger = [
        *only_first[:1],
        ProposalShare(second, strategies[1], "F1", Decimal("0.3"), Decimal("0")),
        ProposalShare(stranger, strategies[1], "F2", Decimal("0.4"), Decimal("0")),
    ]

    # The last case, no shares at all, is the single-allocation shape: with two observed
    # allocations the table accepts it, so the repository is what must refuse it.
    for shares in (only_first, with_stranger, []):
        async with session_factory() as session:
            repo = SqlAlchemyBookingProposalRepository(session)
            proposal = _shared_proposal(discrepancy_id, allocations, strategies, shares=shares)
            with pytest.raises(InvariantViolation):
                await repo.insert(proposal)
            await session.rollback()

    async with session_factory() as session:
        count = (await session.execute(text("SELECT count(*) FROM booking_proposals"))).scalar_one()
        shares_count = (
            await session.execute(text("SELECT count(*) FROM booking_proposal_shares"))
        ).scalar_one()
    assert (count, shares_count) == (0, 0)


async def test_a_share_must_name_a_frozen_fill(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    discrepancy_id, allocations, strategies = await _two_allocations(session_factory)
    first, second = allocations
    shares = [
        ProposalShare(first, strategies[0], "F1", Decimal("0.5"), Decimal("0")),
        ProposalShare(second, strategies[1], "NOT-A-FILL", Decimal("0.4"), Decimal("0")),
    ]

    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        with pytest.raises(InvariantViolation):
            await repo.insert(
                _shared_proposal(discrepancy_id, allocations, strategies, shares=shares)
            )


async def test_a_strategy_is_counted_when_only_a_share_names_it(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    discrepancy_id, allocations, strategies = await _two_allocations(session_factory)
    async with session_factory() as session:
        repo = SqlAlchemyBookingProposalRepository(session)
        await repo.insert(_shared_proposal(discrepancy_id, allocations, strategies))
        await session.commit()
        # The proposal's own strategy column holds the first allocation's strategy only.
        assert await repo.count_for_strategy(strategies[0]) == 1
        assert await repo.count_for_strategy(strategies[1]) == 1
        assert await repo.count_for_strategy(uuid4()) == 0
