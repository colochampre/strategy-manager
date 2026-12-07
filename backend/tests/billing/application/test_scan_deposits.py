"""``ScanDeposits`` on real PostgreSQL (paid-plans PP.5c, S7, S8, D22).

The readers are fakes that hand over what a network's service would, so what is pinned here
is what the scan does with it: a transfer to a given address is credited once, however often
or however concurrently it is read; one network failing leaves the other read; a cursor moves
only forward, after the credits it covers.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.scan_deposits import (
    DepositReadError,
    ScanDeposits,
    ScanReport,
    TransferBatch,
)
from strategy_manager.billing.application.use_cases import CreditOutcome, CreditPayment
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.period import Period
from strategy_manager.billing.domain.prices import Prices
from strategy_manager.billing.domain.transfers import IncomingTransfer
from strategy_manager.billing.infrastructure.scan_store import SqlAlchemyDepositScanStore
from strategy_manager.billing.infrastructure.store import SqlAlchemyBillingStore
from strategy_manager.identity.domain.plan import Plan
from tests.billing.application.test_billing_use_cases import (
    _wait_for_a_backend_waiting_on_the_account_lock,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
#: When the addresses of these tests were given: a day before the transfers, by default.
GIVEN_AT = NOW - timedelta(days=1)
WAIT_SECONDS = 5.0
PRICES = Prices(
    {
        (Plan.PRO, Period.MONTH): Decimal("10"),
        (Plan.PRO, Period.YEAR): Decimal("100"),
        (Plan.PREMIUM, Period.MONTH): Decimal("20"),
        (Plan.PREMIUM, Period.YEAR): Decimal("200"),
    }
)
TRON_ADDRESS = "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"
OTHER_TRON_ADDRESS = "TLsV52sRDL79HXGGm9yzwKibb6BeruhUzy"
BSC_ADDRESS = "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01"
OTHER_BSC_ADDRESS = "0x1111111111111111111111111111111111111111"


class _Clock:
    def now(self) -> datetime:
        return NOW


@dataclass
class FakeReader:
    """Hands over ``batches`` in order, and records what it was asked."""

    network: Network
    batches: list[TransferBatch] = field(default_factory=list)
    fail_with: Exception | None = None
    #: Raise after this many batches were handed over, instead of before the first.
    fail_after: int = 0
    calls: list[tuple[list[str], int | None]] = field(default_factory=list)

    async def read(
        self, addresses: Sequence[str], after_block: int | None
    ) -> AsyncIterator[TransferBatch]:
        self.calls.append((list(addresses), after_block))
        for index, batch in enumerate(self.batches):
            if self.fail_with is not None and index == self.fail_after:
                raise self.fail_with
            yield batch
        if self.fail_with is not None and self.fail_after >= len(self.batches):
            raise self.fail_with


class FailingCredit:
    """The real ``CreditPayment``, except that it fails on one transaction with a database
    error, which leaves the session's transaction broken until it is rolled back."""

    def __init__(self, real: CreditPayment, fail_on: str, session: AsyncSession) -> None:
        self._real = real
        self._fail_on = fail_on
        self._session = session

    async def execute(self, user_id: UUID, **values: Any) -> CreditOutcome:
        if values["tx_id"] == self._fail_on:
            await self._session.execute(text("SELECT 1 / 0"))
        return await self._real.execute(user_id, **values)


@pytest.fixture
async def factory(pg_session_factory: Factory) -> AsyncIterator[Factory]:  # noqa: F811
    async def clean() -> None:
        async with pg_session_factory() as session:
            await session.execute(text("TRUNCATE users CASCADE"))
            await session.execute(text("TRUNCATE deposit_scan_cursors"))
            await session.commit()

    await clean()
    yield pg_session_factory
    await clean()


async def _user(factory: Factory) -> UUID:
    async with factory() as session:
        user_id = await seed_user(session, f"user-{uuid4()}@example.com")
        await session.commit()
    return user_id


async def _give(
    factory: Factory,
    user: UUID,
    network: Network,
    address: str,
    index: int,
    *,
    at: datetime = GIVEN_AT,
) -> None:
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO deposit_addresses (id, user_id, network, index, address, created_at) "
                "VALUES (gen_random_uuid(), :u, :n, :i, :a, :c)"
            ),
            {"u": user, "n": network.value, "i": index, "a": address, "c": at},
        )
        await session.commit()


def _transfer(
    network: Network,
    tx_id: str,
    recipient: str,
    amount: str,
    block: int | None = None,
    *,
    at: datetime = NOW,
) -> IncomingTransfer:
    return IncomingTransfer(network, tx_id, recipient, Decimal(amount), block, at)


def _tron(tx_id: str, recipient: str, amount: str, *, at: datetime = NOW) -> IncomingTransfer:
    return _transfer(Network.TRON, tx_id, recipient, amount, at=at)


def _bsc(tx_id: str, recipient: str, amount: str, block: int) -> IncomingTransfer:
    return _transfer(Network.BSC, tx_id, recipient, amount, block)


async def _scan(
    factory: Factory,
    readers: Sequence[FakeReader],
    *,
    fail_on: str | None = None,
    prices: Prices = PRICES,
) -> ScanReport:
    async with factory() as session:
        credit: Any = CreditPayment(SqlAlchemyBillingStore(session), prices, session)
        if fail_on is not None:
            credit = FailingCredit(credit, fail_on, session)
        return await ScanDeposits(
            readers, SqlAlchemyDepositScanStore(session), credit, session, _Clock()
        ).execute()


async def _entries(factory: Factory) -> list[dict[str, Any]]:
    async with factory() as session:
        rows = await session.execute(text("SELECT * FROM billing_entries ORDER BY seq"))
        return [dict(row._mapping) for row in rows]


async def _balance(factory: Factory, user: UUID) -> Decimal:
    async with factory() as session:
        found = (
            await session.execute(
                text("SELECT balance FROM billing_accounts WHERE user_id = :u"), {"u": user}
            )
        ).scalar_one_or_none()
    return Decimal(0) if found is None else Decimal(found)


async def _cursor(factory: Factory, network: Network) -> int | None:
    async with factory() as session:
        return await SqlAlchemyDepositScanStore(session).cursor(network)


# --- crediting ------------------------------------------------------------------------------


async def test_a_transfer_to_a_given_address_is_credited_in_full_with_its_network_and_id(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    reader = FakeReader(
        Network.TRON, [TransferBatch((_tron("hash1:" + TRON_ADDRESS, TRON_ADDRESS, "7.5"),))]
    )

    report = await _scan(factory, [reader])

    assert await _balance(factory, user) == Decimal("7.5")
    [entry] = await _entries(factory)
    assert (entry["kind"], entry["network"], entry["tx_id"], entry["amount"]) == (
        "PAYMENT",
        "TRON",
        "hash1:" + TRON_ADDRESS,
        Decimal("7.5"),
    )
    assert entry["created_at"] == NOW
    assert [(n.network, n.credited, n.failed) for n in report.networks] == [
        (Network.TRON, 1, False)
    ]


async def test_the_reader_is_given_the_addresses_as_stored_and_no_cursor_the_first_time(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    reader = FakeReader(Network.BSC)

    await _scan(factory, [reader])

    assert reader.calls == [([BSC_ADDRESS], None)]


async def test_a_transfer_to_an_address_nobody_was_given_is_ignored(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    reader = FakeReader(
        Network.TRON, [TransferBatch((_tron("hash1:x", OTHER_TRON_ADDRESS, "10"),))]
    )

    report = await _scan(factory, [reader])

    assert await _entries(factory) == []
    assert (report.networks[0].credited, report.networks[0].ignored) == (0, 1)


async def test_a_transfer_older_than_its_address_is_not_credited_and_is_logged(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    # An address is a wallet's own: whatever reached it before it was given to a user (the
    # owner's own test, say) is not that user's money. Read with its whole history on TRON,
    # and within the first lookback on BNB Chain, so the scan has to tell it apart.
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    reader = FakeReader(
        Network.TRON,
        [
            TransferBatch(
                (_tron("old:" + TRON_ADDRESS, TRON_ADDRESS, "1", at=GIVEN_AT - timedelta(hours=1)),)
            )
        ],
    )

    with caplog.at_level(logging.WARNING):
        report = await _scan(factory, [reader])

    assert await _entries(factory) == []
    assert await _balance(factory, user) == Decimal(0)
    assert (report.networks[0].credited, report.networks[0].ignored) == (0, 1)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("TRON" in w and "before its address was given" in w for w in warnings), warnings


async def test_a_transfer_minutes_before_its_address_was_stored_is_still_credited(
    factory: Factory,
) -> None:
    # The server's clock and a block's are not the same clock: a payment cannot come before
    # its address was shown, but a few minutes of difference must never cost one.
    user = await _user(factory)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    reader = FakeReader(
        Network.BSC,
        [
            TransferBatch(
                (
                    _transfer(
                        Network.BSC, "0xh:1", BSC_ADDRESS, "4", 10,
                        at=GIVEN_AT - timedelta(minutes=4),
                    ),
                ),
                through_block=10,
            )
        ],
    )

    report = await _scan(factory, [reader])

    assert report.networks[0].credited == 1
    assert await _balance(factory, user) == Decimal("4")


async def test_a_transfer_of_zero_is_ignored_and_one_below_it_never_reaches_the_ledger(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    reader = FakeReader(
        Network.TRON,
        [
            TransferBatch(
                (
                    _tron("hash1:a", TRON_ADDRESS, "0"),
                    _tron("hash2:a", TRON_ADDRESS, "0.000001"),
                )
            )
        ],
    )

    report = await _scan(factory, [reader])

    [entry] = await _entries(factory)
    assert (entry["tx_id"], entry["amount"]) == ("hash2:a", Decimal("0.000001"))
    assert (report.networks[0].credited, report.networks[0].ignored) == (1, 1)


async def test_a_bnb_chain_recipient_matches_in_any_case(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    reader = FakeReader(
        Network.BSC, [TransferBatch((_bsc("0xh:0", BSC_ADDRESS.lower(), "3", 5),), 5)]
    )

    await _scan(factory, [reader])

    assert await _balance(factory, user) == Decimal("3")


async def test_a_tron_recipient_is_matched_as_written(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    reader = FakeReader(
        Network.TRON, [TransferBatch((_tron("hash1:x", TRON_ADDRESS.lower(), "3"),))]
    )

    await _scan(factory, [reader])

    assert await _entries(factory) == []


async def test_a_transfer_read_twice_is_credited_once(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    batch = TransferBatch((_tron("hash1:" + TRON_ADDRESS, TRON_ADDRESS, "10"),))

    first = await _scan(factory, [FakeReader(Network.TRON, [batch])])
    again = await _scan(factory, [FakeReader(Network.TRON, [batch])])

    assert await _balance(factory, user) == Decimal("10")
    assert len(await _entries(factory)) == 1
    assert (first.networks[0].credited, first.networks[0].already_credited) == (1, 0)
    assert (again.networks[0].credited, again.networks[0].already_credited) == (0, 1)


async def test_one_transaction_paying_two_users_credits_both(factory: Factory) -> None:
    first, second = await _user(factory), await _user(factory)
    await _give(factory, first, Network.TRON, TRON_ADDRESS, 0)
    await _give(factory, second, Network.TRON, OTHER_TRON_ADDRESS, 1)
    reader = FakeReader(
        Network.TRON,
        [
            TransferBatch(
                (
                    _tron("samehash:" + TRON_ADDRESS, TRON_ADDRESS, "4"),
                    _tron("samehash:" + OTHER_TRON_ADDRESS, OTHER_TRON_ADDRESS, "6"),
                )
            )
        ],
    )

    await _scan(factory, [reader])

    assert (await _balance(factory, first), await _balance(factory, second)) == (
        Decimal("4"),
        Decimal("6"),
    )


async def test_two_scans_at_once_credit_a_transfer_once(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    batch = TransferBatch((_tron("hash1:" + TRON_ADDRESS, TRON_ADDRESS, "10"),))
    holder = factory()
    await SqlAlchemyBillingStore(holder).lock(user)  # both start while the account row is held

    first = asyncio.create_task(_scan(factory, [FakeReader(Network.TRON, [batch])]))
    second = asyncio.create_task(_scan(factory, [FakeReader(Network.TRON, [batch])]))
    try:
        await _wait_for_a_backend_waiting_on_the_account_lock(factory)
        assert not first.done() and not second.done()
    finally:
        # Whatever happened, let go of the row: the fixture's cleanup waits on it.
        await holder.rollback()
        await holder.close()

    reports = await asyncio.wait_for(asyncio.gather(first, second), WAIT_SECONDS)

    assert sorted(report.networks[0].credited for report in reports) == [0, 1]
    assert await _balance(factory, user) == Decimal("10")
    assert len(await _entries(factory)) == 1


async def test_a_payment_that_covers_the_armed_purchase_buys_it(factory: Factory) -> None:
    from strategy_manager.billing.application.use_cases import ArmPurchase

    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    async with factory() as session:
        await ArmPurchase(SqlAlchemyBillingStore(session), PRICES, session).execute(
            user, Plan.PRO, Period.MONTH, NOW
        )
    reader = FakeReader(
        Network.TRON, [TransferBatch((_tron("hash1:" + TRON_ADDRESS, TRON_ADDRESS, "10"),))]
    )

    await _scan(factory, [reader])

    async with factory() as session:
        plan, until = (
            await session.execute(
                text("SELECT plan, plan_until FROM users WHERE id = :u"), {"u": user}
            )
        ).one()
    assert plan == "PRO"
    assert until is not None
    assert [entry["kind"] for entry in await _entries(factory)] == ["PAYMENT", "PURCHASE"]


async def test_a_deleted_users_payment_is_recorded_and_buys_nothing(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    async with factory() as session:
        await session.execute(
            text(
                "UPDATE users SET email = 'deleted-' || id::text || '@invalid', "
                "display_name = NULL, deleted_at = now() WHERE id = :id"
            ),
            {"id": user},
        )
        await session.commit()
    reader = FakeReader(
        Network.TRON, [TransferBatch((_tron("hash1:" + TRON_ADDRESS, TRON_ADDRESS, "50"),))]
    )

    report = await _scan(factory, [reader])

    assert await _balance(factory, user) == Decimal("50")
    assert [entry["kind"] for entry in await _entries(factory)] == ["PAYMENT"]
    assert report.networks[0].failed is False


# --- one network failing --------------------------------------------------------------------


async def test_a_network_that_fails_is_logged_by_name_and_the_other_is_still_read(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    bsc = FakeReader(Network.BSC, fail_with=DepositReadError("listing logs: HTTP 429"))
    tron = FakeReader(
        Network.TRON, [TransferBatch((_tron("hash1:" + TRON_ADDRESS, TRON_ADDRESS, "9"),))]
    )

    with caplog.at_level(logging.WARNING):
        report = await _scan(factory, [bsc, tron])

    assert await _balance(factory, user) == Decimal("9")
    assert [(n.network, n.failed) for n in report.networks] == [
        (Network.BSC, True),
        (Network.TRON, False),
    ]
    [failure] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "BSC" in failure.getMessage() and "HTTP 429" in failure.getMessage()


async def test_the_order_of_the_networks_does_not_matter_when_the_first_one_fails(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    tron = FakeReader(Network.TRON, fail_with=DepositReadError("down"))
    bsc = FakeReader(Network.BSC, [TransferBatch((_bsc("0xh:0", BSC_ADDRESS, "2", 7),), 7)])

    await _scan(factory, [tron, bsc])

    assert await _balance(factory, user) == Decimal("2")
    assert await _cursor(factory, Network.BSC) == 7


async def test_a_network_with_no_address_given_is_not_read_and_keeps_its_cursor(
    factory: Factory,
) -> None:
    async with factory() as session:
        await SqlAlchemyDepositScanStore(session).save_cursor(Network.BSC, 40, NOW)
        await session.commit()
    reader = FakeReader(Network.BSC, [TransferBatch((), 90)])

    await _scan(factory, [reader])

    assert reader.calls == []
    assert await _cursor(factory, Network.BSC) == 40


# --- the cursor -----------------------------------------------------------------------------


async def test_the_cursor_advances_across_chunks_and_the_next_run_starts_after_it(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    chunks = [
        TransferBatch((_bsc("0xa:0", BSC_ADDRESS, "1", 10),), 20),
        TransferBatch((), 40),
        TransferBatch((_bsc("0xb:3", BSC_ADDRESS, "2", 55),), 60),
    ]
    reader = FakeReader(Network.BSC, chunks)

    await _scan(factory, [reader])

    assert await _cursor(factory, Network.BSC) == 60
    assert await _balance(factory, user) == Decimal("3")
    again = FakeReader(Network.BSC)
    await _scan(factory, [again])
    assert again.calls == [([BSC_ADDRESS], 60)]


async def test_a_cursor_is_saved_after_each_chunk_so_a_later_failure_keeps_the_earlier_ones(
    factory: Factory,
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    reader = FakeReader(
        Network.BSC,
        [
            TransferBatch((_bsc("0xa:0", BSC_ADDRESS, "1", 10),), 20),
            TransferBatch((_bsc("0xb:0", BSC_ADDRESS, "1", 30),), 40),
        ],
        fail_with=DepositReadError("the third range was refused"),
        fail_after=2,
    )

    report = await _scan(factory, [reader])

    assert report.networks[0].failed is True
    assert await _cursor(factory, Network.BSC) == 40
    assert await _balance(factory, user) == Decimal("2")


async def test_the_cursor_does_not_advance_when_a_credit_of_the_range_fails(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.BSC, BSC_ADDRESS, 0)
    async with factory() as session:
        await SqlAlchemyDepositScanStore(session).save_cursor(Network.BSC, 5, NOW)
        await session.commit()
    chunk = TransferBatch(
        (_bsc("0xa:0", BSC_ADDRESS, "1", 10), _bsc("0xb:0", BSC_ADDRESS, "1", 12)), 20
    )

    with caplog.at_level(logging.ERROR):
        report = await _scan(factory, [FakeReader(Network.BSC, [chunk])], fail_on="0xb:0")

    assert report.networks[0].failed is True
    assert await _cursor(factory, Network.BSC) == 5
    assert any("BSC" in record.getMessage() for record in caplog.records)
    # The next run reads the range again: the first transfer was credited once, the second now is.
    retry = FakeReader(Network.BSC, [chunk])
    await _scan(factory, [retry])
    assert retry.calls[0][1] == 5
    assert await _cursor(factory, Network.BSC) == 20
    assert await _balance(factory, user) == Decimal("2")
    assert len(await _entries(factory)) == 2


async def test_a_chunk_with_no_block_to_keep_moves_no_cursor(factory: Factory) -> None:
    user = await _user(factory)
    await _give(factory, user, Network.TRON, TRON_ADDRESS, 0)
    reader = FakeReader(Network.TRON, [TransferBatch(())])

    await _scan(factory, [reader])

    assert await _cursor(factory, Network.TRON) is None


async def test_a_cursor_never_moves_back(factory: Factory) -> None:
    async with factory() as session:
        store = SqlAlchemyDepositScanStore(session)
        await store.save_cursor(Network.BSC, 100, NOW)
        await store.save_cursor(Network.BSC, 60, NOW)
        await session.commit()

    assert await _cursor(factory, Network.BSC) == 100


async def test_a_network_that_fails_does_not_leave_the_next_one_in_a_broken_transaction(
    factory: Factory,
) -> None:
    first, second = await _user(factory), await _user(factory)
    await _give(factory, first, Network.TRON, TRON_ADDRESS, 0)
    await _give(factory, second, Network.BSC, BSC_ADDRESS, 0)
    tron = FakeReader(Network.TRON, [TransferBatch((_tron("hash1:x", TRON_ADDRESS, "1"),))])
    bsc = FakeReader(Network.BSC, [TransferBatch((_bsc("0xa:0", BSC_ADDRESS, "1", 3),), 3)])

    report = await _scan(factory, [tron, bsc], fail_on="hash1:x")

    assert [(n.network, n.failed) for n in report.networks] == [
        (Network.TRON, True),
        (Network.BSC, False),
    ]
    assert await _balance(factory, second) == Decimal("1")
