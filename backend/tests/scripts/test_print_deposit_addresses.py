"""``scripts/print_deposit_addresses.py``: what the owner runs on the server to see the first
addresses of each configured extended key, and compare them with their wallet before any
user sees one (paid-plans PP.5b, D16, D21).

The keys are injected by replacing the script's ``get_settings`` with a stand-in: ``Settings``
itself is never touched. The script prints no key.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import print_deposit_addresses as script
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.billing.application.deposit_addresses import AssignDepositAddress
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.infrastructure.deposit_store import SqlAlchemyDepositAddressStore
from tests.billing.domain.test_deposit import (
    BSC_ADDRESSES,
    BSC_XPUB,
    TRON_ADDRESSES,
    TRON_XPUB,
)
from tests.ledger.infrastructure.conftest import pg_engine, pg_session_factory  # noqa: F401
from tests.owner import seed_user

COUNTS = {Network.TRON: 3, Network.BSC: 0}


def _settings(tron: str | None, bsc: str | None) -> object:
    return SimpleNamespace(deposit_xpub_tron=tron, deposit_xpub_bsc=bsc)


@pytest.fixture(autouse=True)
def _counts_come_from_a_fake_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """``main`` reads the assigned counts from the database: here it is answered by a fake."""
    monkeypatch.setattr(script, "read_assigned_counts", lambda: COUNTS)


def test_each_configured_network_lists_its_first_addresses() -> None:
    lines, ok = script.render({Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}, 5)
    text = "\n".join(lines)

    assert ok
    for address in [*TRON_ADDRESSES, *BSC_ADDRESSES]:
        assert address in text
    assert TRON_XPUB not in text and BSC_XPUB not in text  # a key is never printed


def test_the_count_says_how_many_addresses() -> None:
    lines, _ = script.render({Network.TRON: TRON_XPUB, Network.BSC: None}, 2)
    text = "\n".join(lines)

    assert TRON_ADDRESSES[0] in text and TRON_ADDRESSES[1] in text
    assert TRON_ADDRESSES[2] not in text


def test_a_network_with_no_key_says_it_is_not_configured() -> None:
    lines, ok = script.render({Network.TRON: None, Network.BSC: BSC_XPUB}, 1)
    text = "\n".join(lines)

    assert ok
    assert "TRON" in text and "not configured" in text
    assert BSC_ADDRESSES[0] in text


def test_an_empty_key_counts_as_not_configured() -> None:
    lines, ok = script.render({Network.TRON: "", Network.BSC: None}, 1)

    assert ok
    assert "\n".join(lines).count("not configured") == 2


def test_a_key_that_does_not_parse_is_reported_without_being_printed() -> None:
    broken = "xpubNOT-A-KEY-THAT-PARSES"

    lines, ok = script.render({Network.TRON: broken, Network.BSC: BSC_XPUB}, 1)
    text = "\n".join(lines)

    assert not ok
    assert "does not parse" in text
    assert broken not in text
    assert BSC_ADDRESSES[0] in text  # the other network is still shown


def test_main_prints_five_addresses_by_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings(TRON_XPUB, BSC_XPUB))

    assert script.main([]) == 0

    out = capsys.readouterr().out
    assert TRON_ADDRESSES[4] in out and BSC_ADDRESSES[4] in out
    assert TRON_XPUB not in out and BSC_XPUB not in out


def test_main_takes_a_count(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings(TRON_XPUB, None))

    assert script.main(["--count", "2"]) == 0

    out = capsys.readouterr().out
    assert TRON_ADDRESSES[1] in out and TRON_ADDRESSES[2] not in out
    assert "not configured" in out


def test_main_fails_when_a_key_does_not_parse(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings("xpubBROKEN", None))

    assert script.main([]) == 1
    assert "xpubBROKEN" not in capsys.readouterr().out


def test_each_network_says_how_many_addresses_are_assigned() -> None:
    lines, ok = script.render({Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}, 1, COUNTS)

    assert ok
    tron = lines.index("TRON:")
    bsc = lines.index("BSC:")
    assert "  assigned: 3" in lines[tron : bsc]
    assert "  assigned: 0" in lines[bsc:]


def test_the_assigned_count_is_given_for_a_network_that_is_not_configured_too() -> None:
    lines, _ = script.render({Network.TRON: None, Network.BSC: BSC_XPUB}, 1, COUNTS)

    assert lines[:2] == ["TRON: not configured", "  assigned: 3"]


def test_without_counts_the_report_is_the_one_it_always_was() -> None:
    lines, _ = script.render({Network.TRON: TRON_XPUB, Network.BSC: None}, 1)

    assert not any("assigned" in line for line in lines)


def test_main_prints_the_assigned_counts_and_nothing_else_about_the_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings(TRON_XPUB, BSC_XPUB))

    assert script.main(["--count", "1"]) == 0

    out = capsys.readouterr().out
    assert "  assigned: 3" in out and "  assigned: 0" in out
    assert "--tron-count 3" in out and "--bsc-count 0" in out  # what the collection script takes


def test_main_fails_without_a_count_when_the_database_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> dict[Network, int]:
        raise ConnectionRefusedError("postgresql://user:hunter2@db/strategy")

    monkeypatch.setattr(script, "get_settings", lambda: _settings(TRON_XPUB, None))
    monkeypatch.setattr(script, "read_assigned_counts", broken)

    assert script.main(["--count", "1"]) == 1

    out = capsys.readouterr()
    assert TRON_ADDRESSES[0] in out.out  # the addresses are still shown
    assert "assigned: unavailable" in out.out
    assert "hunter2" not in out.out + out.err and "postgresql" not in out.out + out.err


@pytest.mark.integration
async def test_the_counts_are_read_from_the_deposit_addresses_table(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
) -> None:
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE users CASCADE"))
        await session.commit()
    keys: dict[Network, str | None] = {Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}
    now = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)
    try:
        for network in (Network.TRON, Network.TRON, Network.BSC):
            async with pg_session_factory() as session:
                user = await seed_user(session, f"user-{uuid4()}@example.com")
                await session.commit()
            async with pg_session_factory() as session:
                await AssignDepositAddress(
                    SqlAlchemyDepositAddressStore(session), keys, session
                ).execute(user, network, now)

        async with pg_session_factory() as session:
            counts = await script.assigned_counts(session)
            assert counts == {Network.TRON: 2, Network.BSC: 1}

        async with pg_session_factory() as session:
            await session.execute(text("DELETE FROM deposit_addresses WHERE network = 'BSC'"))
            await session.commit()
        async with pg_session_factory() as session:
            assert await script.assigned_counts(session) == {Network.TRON: 2, Network.BSC: 0}
    finally:
        async with pg_session_factory() as session:
            await session.execute(text("TRUNCATE users CASCADE"))
            await session.commit()
