"""OKX in the worker's balance reads (okx OKX.3, the read side).

An OKX key is read for its user's pool by the balance sync and by the per-job
balance refresh, signed with that user's own vault key and its passphrase. The
sites live inside ``build_worker_runner``, so they are sliced from its source
the way ``test_main_degraded_exchanges`` slices them; the credential mapping is
a module function and is called.
"""

import inspect
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from strategy_manager import main
from strategy_manager.accounts.domain.exchange_credential import ExchangeCredential
from strategy_manager.reconciliation.application.ports import VenueFillReadError
from strategy_manager.reconciliation.infrastructure.reconciled_close_prices import (
    PublicReconciledClosePrices,
)
from strategy_manager.shared.config import Settings
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.okx.signer import OkxCredentials
from tests.owner import OWNER_ID


def _sliced(start_marker: str, end_marker: str) -> str:
    source = inspect.getsource(main.build_worker_runner)
    body = source[source.index(start_marker) :]
    return body[: body.index(end_marker)]


def _okx(passphrase: str | None) -> ExchangeCredential:
    return ExchangeCredential(
        exchange="okx",
        label="default",
        api_key="OKX-WIRING-KEY-abcd",
        api_secret="OKX-WIRING-SECRET",
        api_passphrase=passphrase,
    )


def test_an_okx_vault_key_signs_with_its_key_secret_and_passphrase() -> None:
    credentials = main.okx_credentials(_okx("OKX-WIRING-PASSPHRASE"))

    assert credentials == OkxCredentials(
        api_key="OKX-WIRING-KEY-abcd",
        api_secret="OKX-WIRING-SECRET",
        passphrase="OKX-WIRING-PASSPHRASE",
    )


def test_an_okx_vault_key_without_its_passphrase_is_refused() -> None:
    with pytest.raises(InvariantViolation, match="passphrase"):
        main.okx_credentials(_okx(None))


def test_the_balance_sync_reads_okx_beside_bybit_and_binance() -> None:
    body = _sliced("async def handle_balance_sync", "async def handle_reservation_sweep")

    assert (
        "for exchange in (BYBIT_EXCHANGE, BINANCE_EXCHANGE, OKX_EXCHANGE, BINGX_EXCHANGE):"
        in body
    )
    assert "if (user_id, exchange) not in active:" in body


def test_the_sync_opens_an_okx_reader_for_okx_and_refuses_an_exchange_it_does_not_know() -> None:
    """It used to read every exchange that was not Bybit as Binance: an OKX key
    would have signed Binance requests."""
    body = _sliced("async def _open_balance_reader", "# The fakes above")

    assert "if exchange == OKX_EXCHANGE:" in body
    assert "OkxBalanceReader(" in body
    assert "okx_credentials(credential)" in body
    assert "if exchange == BINANCE_EXCHANGE:" in body
    assert "raise InvariantViolation(" in body


def test_the_balance_refresh_reads_okx_for_the_owner_with_an_active_key() -> None:
    body = _sliced(
        "async def balance_refresh_reader_for", "async def venue_net_position_reader_for"
    )

    assert "(owner, OKX_EXCHANGE) in active" in body
    assert "_holds_pool(pool_set.by_key, owner, OKX_EXCHANGE)" in body
    assert "factories[OKX_EXCHANGE] = okx_reader" in body
    assert "OkxBalanceReader(" in body


# --- OKX.3b.6: OKX becomes tradeable -----------------------------------------------


def test_the_okx_adapter_is_registered_under_the_dry_run_invariant() -> None:
    body = _sliced("registered: tuple[type[ExchangePort], ...] = (", "for adapter in registered")

    assert "OkxFuturesExchangeAdapter," in body


def test_the_simulated_side_builds_an_okx_exchange_whatever_the_pools() -> None:
    body = _sliced("fakes_by_exchange = {", "simulated_venues = SimulatedVenues(")

    assert "{BYBIT_EXCHANGE, BINANCE_EXCHANGE, OKX_EXCHANGE, BINGX_EXCHANGE}" in body


def test_the_live_adapters_of_a_user_include_okx_signed_with_their_own_key() -> None:
    body = _sliced("async def live_adapters_for", "exchanges_by_mode = ExchangesByMode(")

    assert "_vault_credential(vault, user_id, OKX_EXCHANGE)" in body
    assert "okx_trade_client(" in body
    assert "okx_credentials(okx)" in body
    assert "clients.enter_async_context(" in body
    assert "adapters.append(OkxFuturesExchangeAdapter(" in body


def test_the_lazy_position_reader_of_a_user_with_an_okx_key_and_pool_is_registered() -> None:
    body = _sliced("async def venue_net_position_reader_for", "async def venue_readers_by_mode")

    assert "_holds_pool(pool_set.by_key, owner, OKX_EXCHANGE)" in body
    assert "(owner, OKX_EXCHANGE) in active" in body
    assert "OkxVenuePositionReader(" in body
    assert "okx_trade_client(" in body
    assert "okx_credentials(credential)" in body
    assert "OKX_EXCHANGE, frozenset({\"usdt-m\"}), okx_position_reader" in body


def test_the_booking_sweep_stands_in_for_okx_when_a_user_lost_the_key() -> None:
    body = _sliced(
        "async def handle_reconciliation_prepare_booking", "async def handle_jobs_purge"
    )

    assert "_degraded_fill_readers(_RECONCILED_EXCHANGES)" in body


def test_the_public_open_position_marks_wait_for_the_slowest_venue_okx_included() -> None:
    body = _sliced_app("app.state.open_position_marks = PublicOpenPositionMarks(", "api_router")

    assert "settings.okx_timeout_seconds" in body


def _sliced_app(start_marker: str, end_marker: str) -> str:
    source = inspect.getsource(main.create_app)
    body = source[source.index(start_marker) :]
    return body[: body.index(end_marker)]


def test_the_reconciled_close_prices_wait_for_the_slowest_venue_okx_included() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        bybit_timeout_seconds=3.0,
        binance_timeout_seconds=4.0,
        okx_timeout_seconds=25.0,
    )

    prices = PublicReconciledClosePrices.from_settings(settings)

    assert prices._timeout_seconds == 25.0


def test_the_reconciliation_markets_of_a_user_include_an_okx_pool_with_an_active_key() -> None:
    okx_market = ("okx", "usdt-m", "USDT")

    per_user = main._reconciliation_markets_per_user(
        {(OWNER_ID, okx_market): object()},  # type: ignore[dict-item]
        frozenset({(OWNER_ID, "okx")}),
        frozenset({OWNER_ID}),
        warn=False,
    )

    assert per_user == {OWNER_ID: [okx_market]}


class _OkxVault:
    """Hands out an OKX key (with its passphrase) that names its user."""

    def __init__(self) -> None:
        self.loads: list[tuple[UUID, str]] = []

    async def load(self, user_id: UUID, exchange: str) -> ExchangeCredential:
        self.loads.append((user_id, exchange))
        return ExchangeCredential(
            exchange="okx",
            label="default",
            api_key=f"okx-key-of-{str(user_id)[:8]}",
            api_secret="OKX-WIRING-SECRET",
            api_passphrase="OKX-WIRING-PASSPHRASE",
        )


def _fake_okx_client(signed_with: list[OkxCredentials]) -> Any:
    @asynccontextmanager
    async def _client(settings: object, credentials: OkxCredentials):  # type: ignore[no-untyped-def]
        signed_with.append(credentials)
        yield object()

    return _client


async def test_a_users_okx_position_reader_is_signed_with_their_own_key_and_passphrase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed_with: list[OkxCredentials] = []
    monkeypatch.setattr(main, "okx_trade_client", _fake_okx_client(signed_with))
    vault = _OkxVault()

    async with AsyncExitStack() as clients:
        readers = await main._user_position_readers(
            vault=vault,  # type: ignore[arg-type]
            clients=clients,
            settings=object(),  # type: ignore[arg-type]
            user_id=OWNER_ID,
            exchanges=["okx"],
        )

    assert [(reader.exchange, type(reader).__name__) for reader in readers] == [
        ("okx", "OkxVenuePositionReader")
    ]
    assert vault.loads == [(OWNER_ID, "okx")]
    assert signed_with == [
        OkxCredentials(
            api_key=f"okx-key-of-{str(OWNER_ID)[:8]}",
            api_secret="OKX-WIRING-SECRET",  # noqa: S106
            passphrase="OKX-WIRING-PASSPHRASE",  # noqa: S106
        )
    ]


async def test_a_users_okx_fill_reader_is_real_when_keyed_and_degraded_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed_with: list[OkxCredentials] = []
    monkeypatch.setattr(main, "okx_trade_client", _fake_okx_client(signed_with))

    class _Settings:
        reconciliation_booking_prepare_page_limit = 10
        reconciliation_booking_prepare_max_pages = 7

    vault = _OkxVault()
    async with AsyncExitStack() as clients:
        keyed = await main._user_fill_readers(
            vault=vault,  # type: ignore[arg-type]
            clients=clients,
            settings=_Settings(),  # type: ignore[arg-type]
            user_id=OWNER_ID,
            keyed=["okx"],
        )
        unkeyed = await main._user_fill_readers(
            vault=vault,  # type: ignore[arg-type]
            clients=clients,
            settings=_Settings(),  # type: ignore[arg-type]
            user_id=OWNER_ID,
            keyed=[],
        )

    assert {r.exchange: type(r).__name__ for r in keyed} == {
        "okx": "OkxVenueFillReader",
        "bybit": "_DegradedVenueFillReader",
        "binance": "_DegradedVenueFillReader",
        "bingx": "_DegradedVenueFillReader",
    }
    assert {r.exchange: type(r).__name__ for r in unkeyed}["okx"] == "_DegradedVenueFillReader"
    [real] = [r for r in keyed if r.exchange == "okx"]
    assert real._max_pages == 7  # type: ignore[attr-defined]
    assert vault.loads == [(OWNER_ID, "okx")]
    assert len(signed_with) == 1


async def test_the_degraded_okx_fill_reader_claims_okx_and_raises_the_swallowable_error() -> None:
    [reader] = main._degraded_fill_readers(["okx"])
    now = datetime(2026, 12, 14, tzinfo=UTC)

    assert (reader.exchange, reader.venues) == ("okx", frozenset({"usdt-m"}))
    with pytest.raises(VenueFillReadError, match="okx"):
        await reader.fills_in_window(("okx", "usdt-m", "USDT"), "STXUSDT", now, now)
