"""Migration ``0052`` -- whether a delivery runs an opening (skipped-openings SO.2, contract L6).

* ``signal_deliveries.opens`` is a NOT NULL boolean once the upgrade has run.
* Every existing delivery is backfilled, in this order:
  1. from the ``halves`` of its ``delivery.process`` job, when the job still exists
     (``open`` and ``close_and_open`` open; ``close`` does not);
  2. otherwise from its signal's kind, recomputed with the prior signal of the same
     strategy and symbol: an opening opens, a close does not, a reverse opens unless the
     delivery's subscription had left (``left_at``) at or before the signal arrived, in
     which case it got the close half only;
  3. anything the kind cannot classify (no move, or a same-side move) does not open.
* The downgrade drops the column.

Real PostgreSQL, one database per scenario, seeded at ``0051``.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from tests.migrations.test_0038_strategy_sharing import _alembic, _query
from tests.migrations.test_0041_protective_stops import World
from tests.pg_head_schema import migrated_database

pytestmark = pytest.mark.integration

_DB_NAME = "strategy_manager_test_delivery_opens"
_T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def _signal(url: str, strategy: UUID, symbol: str, size: int, minutes: int) -> UUID:
    signal = uuid4()
    _query(
        url,
        "INSERT INTO signals (id, strategy_id, idempotency_key, raw_payload, action, "
        "contracts, position_size, price, symbol, signal_type, received_at) VALUES (:id, :s, "
        ":k, '{}'::jsonb, 'buy', 1, :size, 2, :sym, 'ENTRY', :at)",
        {
            "id": signal,
            "s": strategy,
            "k": str(uuid4()),
            "size": size,
            "sym": symbol,
            "at": _T0 + timedelta(minutes=minutes),
        },
    )
    return signal


def _delivery(url: str, signal: UUID, subscription: UUID, user: UUID) -> UUID:
    delivery = uuid4()
    _query(
        url,
        "INSERT INTO signal_deliveries (id, signal_id, subscription_id, user_id) "
        "VALUES (:id, :sig, :sub, :u)",
        {"id": delivery, "sig": signal, "sub": subscription, "u": user},
    )
    return delivery


def _job(url: str, delivery: UUID, halves: str) -> None:
    _query(
        url,
        "INSERT INTO jobs (kind, payload, status, dedupe_key) VALUES ('delivery.process', "
        "CAST(:payload AS jsonb), 'DONE', :key)",
        {
            "payload": f'{{"delivery_id": "{delivery}", "halves": "{halves}"}}',
            "key": f"delivery:{delivery}",
        },
    )


def _seat(url: str, world: World, *, left_after_minutes: int | None) -> tuple[UUID, UUID]:
    """Another user's LEAVING subscription to the world's strategy, which left
    ``left_after_minutes`` after ``_T0``."""
    user = uuid4()
    _query(url, "INSERT INTO users (id, email) VALUES (:id, :e)", {"id": user, "e": f"{user}@x.io"})
    pool = _query(
        url,
        "INSERT INTO capital_pools (user_id, exchange, venue, settlement_currency, "
        "min_order_size) VALUES (:u, 'bybit', 'usdt-m', 'USDT', 5) RETURNING id",
        {"u": user},
    )[0][0]
    subscription = uuid4()
    _query(
        url,
        "INSERT INTO subscriptions (id, user_id, strategy_id, pool_id, allocation_percent, "
        "status, left_at) VALUES (:id, :u, :s, :p, 20, 'LEAVING', :left)",
        {
            "id": subscription,
            "u": user,
            "s": world.strategy,
            "p": pool,
            "left": _T0 + timedelta(minutes=left_after_minutes or 0),
        },
    )
    return subscription, user


@pytest.fixture(scope="module")
def deliveries() -> Iterator[tuple[str, dict[str, UUID]]]:
    """Every case seeded at ``0051``, then upgraded once: ``(url, name -> delivery)``."""
    with migrated_database(_DB_NAME, "0051") as url:
        world = World(url)
        sub, user = world.subscription, world.user
        named: dict[str, UUID] = {}

        # No job. ETH: open, close, open, reverse, close.
        opening = _signal(url, world.strategy, "ETHUSDT.P", 1, 0)
        closing = _signal(url, world.strategy, "ETHUSDT.P", 0, 1)
        reopening = _signal(url, world.strategy, "ETHUSDT.P", 1, 2)
        reverse = _signal(url, world.strategy, "ETHUSDT.P", -1, 10)
        last_close = _signal(url, world.strategy, "ETHUSDT.P", 0, 11)
        named["open"] = _delivery(url, opening, sub, user)
        named["close"] = _delivery(url, closing, sub, user)
        named["reopening"] = _delivery(url, reopening, sub, user)
        named["reverse_active"] = _delivery(url, reverse, sub, user)
        named["last_close"] = _delivery(url, last_close, sub, user)

        # A seat that left at minute 5 (before the reverse at 10): it got the close only.
        left_early, early_user = _seat(url, world, left_after_minutes=5)
        named["reverse_left_before"] = _delivery(url, reverse, left_early, early_user)
        # A seat that left at minute 20 (after the reverse): it was still active for it.
        left_late, late_user = _seat(url, world, left_after_minutes=20)
        named["reverse_left_after"] = _delivery(url, reverse, left_late, late_user)

        # No move, and a same-side move: nothing to classify.
        _signal(url, world.strategy, "SOLUSDT.P", 1, 0)
        same_side = _signal(url, world.strategy, "SOLUSDT.P", 2, 1)
        named["same_side"] = _delivery(url, same_side, sub, user)
        flat = _signal(url, world.strategy, "XRPUSDT.P", 0, 0)
        named["flat_to_flat"] = _delivery(url, flat, sub, user)

        # The job wins over the kind: an opening signal whose job says close, a closing
        # signal whose job says close_and_open, and a plain open.
        _signal(url, world.strategy, "ADAUSDT.P", 1, 0)
        job_close_on_open = _signal(url, world.strategy, "DOGEUSDT.P", 1, 0)
        named["job_close"] = _delivery(url, job_close_on_open, sub, user)
        _job(url, named["job_close"], "close")
        _signal(url, world.strategy, "LTCUSDT.P", 1, 0)
        job_both_on_close = _signal(url, world.strategy, "LTCUSDT.P", 0, 1)
        named["job_both"] = _delivery(url, job_both_on_close, sub, user)
        _job(url, named["job_both"], "close_and_open")
        job_open = _signal(url, world.strategy, "BNBUSDT.P", 0, 0)
        named["job_open"] = _delivery(url, job_open, sub, user)
        _job(url, named["job_open"], "open")

        # The same symbol on ANOTHER strategy is not a prior of this one.
        other_strategy = uuid4()
        _query(
            url,
            "INSERT INTO strategies (id, author_id, name, exchange, venue, settlement_currency, "
            "fill_mode, webhook_secret_hash, webhook_secret_last4) VALUES (:id, :u, 'second', "
            "'bybit', 'usdt-m', 'USDT', 'PARTIAL', 'fixture-hash', 'fxtr')",
            {"id": other_strategy, "u": user},
        )
        _signal(url, other_strategy, "TRXUSDT.P", 1, 0)
        first_of_trx = _signal(url, world.strategy, "TRXUSDT.P", 1, 1)
        named["first_of_its_strategy"] = _delivery(url, first_of_trx, sub, user)

        _alembic(url, "upgrade", "0052")
        yield url, named


@pytest.mark.parametrize(
    ("name", "opens"),
    [
        ("open", True),
        ("close", False),
        ("reopening", True),
        ("reverse_active", True),
        ("last_close", False),
        ("reverse_left_before", False),
        ("reverse_left_after", True),
        ("same_side", False),
        ("flat_to_flat", False),
        ("job_close", False),
        ("job_both", True),
        ("job_open", True),
        ("first_of_its_strategy", True),
    ],
)
def test_each_existing_delivery_is_backfilled_by_the_rule(
    deliveries: tuple[str, dict[str, UUID]], name: str, opens: bool
) -> None:
    url, named = deliveries
    [(value,)] = _query(
        url, "SELECT opens FROM signal_deliveries WHERE id = :id", {"id": named[name]}
    )
    assert value is opens


def test_the_column_is_not_null_after_the_upgrade(
    deliveries: tuple[str, dict[str, UUID]],
) -> None:
    url, _ = deliveries
    assert _query(
        url,
        "SELECT data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'signal_deliveries' AND column_name = 'opens'",
    ) == [("boolean", "NO")]
    assert _query(url, "SELECT count(*) FROM signal_deliveries WHERE opens IS NULL") == [(0,)]


def test_the_downgrade_drops_the_column_and_keeps_the_deliveries() -> None:
    with migrated_database(_DB_NAME + "_down", "0052") as url:
        world = World(url)
        signal = _signal(url, world.strategy, "ETHUSDT.P", 1, 0)
        # At 0052 the column is NOT NULL and has no default: it must be written.
        delivery = uuid4()
        _query(
            url,
            "INSERT INTO signal_deliveries (id, signal_id, subscription_id, user_id, opens) "
            "VALUES (:id, :sig, :sub, :u, true)",
            {"id": delivery, "sig": signal, "sub": world.subscription, "u": world.user},
        )

        _alembic(url, "downgrade", "0051")

        assert _query(
            url,
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'signal_deliveries' AND column_name = 'opens'",
        ) == []
        assert _query(url, "SELECT id FROM signal_deliveries") == [(delivery,)]
