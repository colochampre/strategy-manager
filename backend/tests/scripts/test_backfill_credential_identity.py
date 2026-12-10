"""``scripts/backfill_credential_identity.py``: gives the keys stored before account
uniqueness what the rule compares (account-uniqueness AU.2, S3, D4).

Real PostgreSQL with the real vault, sealed under a throwaway master key; the
Bybit account read is a fake (no credential, no network). The script previews by
default, writes only with ``--confirm``, skips a row that would collide with another
user's active key, and prints COUNTS only: never a key, a fingerprint, an account
id, an e-mail or a last-4.
"""

import os
from uuid import UUID

import backfill_credential_identity as script
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.accounts.domain.errors import VenueUnreachable
from strategy_manager.accounts.domain.exchange_credential import (
    CredentialIdentity,
    ExchangeCredential,
    KeyFacts,
)
from strategy_manager.accounts.infrastructure.credential_vault import SqlAlchemyCredentialVault
from strategy_manager.accounts.infrastructure.models import ExchangeCredentialRow
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.crypto import (
    MASTER_KEY_BYTES,
    EnvelopeCipher,
    KeyFingerprinter,
)
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import OWNER_ID, seed_other_user, seed_owner

pytestmark = pytest.mark.integration

FACTS = KeyFacts.unrecorded(trade_capable=True)
SECRET = "BACKFILL-FAKE-SECRET-wxyz"
BYBIT_ONE = "BACKFILL-BYBIT-KEY-0001"
BYBIT_TWO = "BACKFILL-BYBIT-KEY-0002"
BINANCE_ONE = "BACKFILL-BINANCE-KEY-0003"
ACCOUNTS = {BYBIT_ONE: "900000001", BYBIT_TWO: "900000002"}


@pytest.fixture
def master_key() -> bytes:
    return os.urandom(MASTER_KEY_BYTES)


@pytest.fixture
def fingerprinter() -> KeyFingerprinter:
    return KeyFingerprinter(os.urandom(MASTER_KEY_BYTES))


@pytest.fixture(autouse=True)
async def _clean(pg_session_factory: async_sessionmaker[AsyncSession]) -> None:  # noqa: F811
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE exchange_credentials CASCADE"))
        await seed_owner(session)
        await session.commit()


class FakeVenue:
    """Answers Bybit's account id for a key from ``ACCOUNTS`` and records every key it
    was asked about, or fails as the venue does."""

    def __init__(self, error: Exception | None = None) -> None:
        self.asked: list[str] = []
        self._error = error

    async def account_id(self, credential: ExchangeCredential) -> str | None:
        self.asked.append(credential.api_key)
        if self._error is not None:
            raise self._error
        return ACCOUNTS.get(credential.api_key)


async def _legacy_key(
    factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    user_id: UUID,
    api_key: str,
    *,
    exchange: str = "bybit",
    identity: CredentialIdentity | None = None,
) -> None:
    """A key as the vault held it before the rule: no identity (or one given)."""
    async with factory() as session:
        await SqlAlchemyCredentialVault(session, EnvelopeCipher(master_key), SystemClock()).store(
            user_id,
            ExchangeCredential(
                exchange=exchange, label="default", api_key=api_key, api_secret=SECRET
            ),
            FACTS,
            identity,
        )
        await session.commit()


async def _user(factory: async_sessionmaker[AsyncSession]) -> UUID:
    async with factory() as session:
        user = await seed_other_user(session)
        await session.commit()
    return user


async def _rows(factory: async_sessionmaker[AsyncSession]) -> list[ExchangeCredentialRow]:
    async with factory() as session:
        result = await session.execute(
            select(ExchangeCredentialRow).order_by(
                ExchangeCredentialRow.exchange, ExchangeCredentialRow.api_key_last4
            )
        )
        return list(result.scalars())


async def _run(
    factory: async_sessionmaker[AsyncSession],
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
    venue: FakeVenue,
    *,
    confirm: bool,
) -> script.Report:
    return await script.run(
        confirm=confirm,
        sessions=factory,
        cipher=EnvelopeCipher(master_key),
        fingerprinter=fingerprinter,
        read_account_id=venue.account_id,
    )


async def test_a_preview_reports_what_it_would_write_and_writes_nothing(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _user(pg_session_factory)
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)
    await _legacy_key(pg_session_factory, master_key, other, BINANCE_ONE, exchange="binance")
    before = await _rows(pg_session_factory)

    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=False)

    assert report.confirmed is False
    assert report.by_exchange["bybit"].pending == 1
    assert report.by_exchange["bybit"].would_write == 1
    assert report.by_exchange["bybit"].written == 0
    assert report.by_exchange["binance"].would_write == 1
    after = await _rows(pg_session_factory)
    assert [(r.api_key_fingerprint, r.exchange_account_id) for r in after] == [
        (None, None),
        (None, None),
    ]
    assert [r.updated_at for r in after] == [r.updated_at for r in before]


async def test_confirm_writes_the_fingerprint_and_on_bybit_the_account_id(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _user(pg_session_factory)
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)
    await _legacy_key(pg_session_factory, master_key, other, BINANCE_ONE, exchange="binance")
    venue = FakeVenue()

    report = await _run(pg_session_factory, master_key, fingerprinter, venue, confirm=True)

    assert report.confirmed is True
    assert report.by_exchange["bybit"].written == 1
    assert report.by_exchange["binance"].written == 1
    by_exchange = {row.exchange: row for row in await _rows(pg_session_factory)}
    assert by_exchange["bybit"].api_key_fingerprint == fingerprinter.fingerprint(BYBIT_ONE)
    assert by_exchange["bybit"].exchange_account_id == "900000001"
    assert by_exchange["binance"].api_key_fingerprint == fingerprinter.fingerprint(BINANCE_ONE)
    assert by_exchange["binance"].exchange_account_id is None
    # Binance offers no account id to read, so the venue was asked about Bybit only.
    assert venue.asked == [BYBIT_ONE]


async def test_a_second_run_finds_nothing_left_to_do(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)
    await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)
    venue = FakeVenue()

    report = await _run(pg_session_factory, master_key, fingerprinter, venue, confirm=True)

    assert report.by_exchange == {}
    assert venue.asked == []


async def test_a_key_that_would_collide_with_another_users_active_key_is_skipped(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    """Two users saved one Binance key before the rule. The first is backfilled and
    holds the fingerprint; the second would collide, so it is skipped and counted,
    and never written."""
    other = await _user(pg_session_factory)
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BINANCE_ONE, exchange="binance")
    await _legacy_key(pg_session_factory, master_key, other, BINANCE_ONE, exchange="binance")

    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)

    binance = report.by_exchange["binance"]
    assert (binance.pending, binance.written, binance.collisions) == (2, 1, 1)
    rows = await _rows(pg_session_factory)
    assert sorted(row.api_key_fingerprint is None for row in rows) == [False, True]


async def test_a_bybit_key_of_an_account_another_user_already_holds_is_skipped(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    """A different key, the same Bybit account: caught by the account id."""
    other = await _user(pg_session_factory)
    await _legacy_key(
        pg_session_factory,
        master_key,
        other,
        BYBIT_TWO,
        identity=CredentialIdentity("e" * 64, "900000001"),
    )
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)

    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)

    bybit = report.by_exchange["bybit"]
    assert (bybit.written, bybit.collisions) == (0, 1)
    owner_row = next(row for row in await _rows(pg_session_factory) if row.user_id == OWNER_ID)
    assert (owner_row.api_key_fingerprint, owner_row.exchange_account_id) == (None, None)


async def test_a_preview_counts_the_same_collision_without_writing(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _user(pg_session_factory)
    await _legacy_key(
        pg_session_factory,
        master_key,
        other,
        BYBIT_TWO,
        identity=CredentialIdentity("e" * 64, "900000001"),
    )
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)

    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=False)

    assert report.by_exchange["bybit"].collisions == 1
    assert report.by_exchange["bybit"].would_write == 0


async def test_an_unreadable_bybit_account_still_gets_its_fingerprint_and_is_retried_later(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)

    report = await _run(
        pg_session_factory,
        master_key,
        fingerprinter,
        FakeVenue(error=VenueUnreachable("bybit could not be read (HTTP 503)")),
        confirm=True,
    )

    bybit = report.by_exchange["bybit"]
    assert (bybit.written, bybit.account_id_unavailable) == (1, 1)
    (row,) = await _rows(pg_session_factory)
    assert row.api_key_fingerprint == fingerprinter.fingerprint(BYBIT_ONE)
    assert row.exchange_account_id is None

    retry = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)

    assert retry.by_exchange["bybit"].written == 1
    (row,) = await _rows(pg_session_factory)
    assert row.exchange_account_id == "900000001"


async def test_a_deactivated_key_is_left_alone(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)
    async with pg_session_factory() as session:
        await session.execute(text("UPDATE exchange_credentials SET is_active = false"))
        await session.commit()

    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)

    assert report.by_exchange == {}
    (row,) = await _rows(pg_session_factory)
    assert row.api_key_fingerprint is None


async def test_a_key_that_does_not_open_is_counted_and_the_rest_go_on(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
) -> None:
    other = await _user(pg_session_factory)
    await _legacy_key(pg_session_factory, os.urandom(MASTER_KEY_BYTES), OWNER_ID, BYBIT_ONE)
    await _legacy_key(pg_session_factory, master_key, other, BYBIT_TWO)

    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)

    bybit = report.by_exchange["bybit"]
    assert (bybit.pending, bybit.written, bybit.unopenable) == (2, 1, 1)
    assert script.exit_code(report) == 1


async def test_the_printed_report_is_counts_only(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
    master_key: bytes,
    fingerprinter: KeyFingerprinter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = await _user(pg_session_factory)
    await _legacy_key(pg_session_factory, master_key, OWNER_ID, BYBIT_ONE)
    await _legacy_key(pg_session_factory, master_key, other, BYBIT_TWO)
    report = await _run(pg_session_factory, master_key, fingerprinter, FakeVenue(), confirm=True)

    script.print_report(report)

    out = capsys.readouterr().out
    assert "bybit" in out
    assert "written=2" in out
    for leaked in (
        "BACKFILL-BYBIT-KEY",
        "0001",
        "0002",
        "900000001",
        "900000002",
        fingerprinter.fingerprint(BYBIT_ONE),
        "@",
    ):
        assert leaked not in out


def test_a_preview_says_it_is_one_and_how_to_write(capsys: pytest.CaptureFixture[str]) -> None:
    script.print_report(
        script.Report(confirmed=False, by_exchange={"bybit": script.ExchangeReport(pending=1)})
    )

    out = capsys.readouterr().out
    assert "PREVIEW" in out
    assert "--confirm" in out
