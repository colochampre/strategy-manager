"""BingX in the worker (bingx BX.3, the read side, and BX.6.5, trading).

A BingX key is read for its user's pool by the balance sync and by the per-job
balance refresh, signed with that user's own vault key. Since BX.6.5 the same key
signs that user's BingX adapter and reconciliation readers. The sites live inside
``build_worker_runner``, so they are sliced from its source the way
``test_main_okx_wiring`` slices them; the module functions are called.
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
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from tests.owner import OWNER_ID


def _sliced(start_marker: str, end_marker: str) -> str:
    source = inspect.getsource(main.build_worker_runner)
    body = source[source.index(start_marker) :]
    return body[: body.index(end_marker)]


def test_the_balance_sync_reads_bingx_beside_the_other_venues() -> None:
    body = _sliced("async def handle_balance_sync", "async def handle_reservation_sweep")

    assert (
        "for exchange in (BYBIT_EXCHANGE, BINANCE_EXCHANGE, OKX_EXCHANGE, BINGX_EXCHANGE):" in body
    )


def test_the_sync_opens_a_bingx_reader_for_bingx_signed_with_the_key_and_secret() -> None:
    body = _sliced("async def _open_balance_reader", "# The fakes above")

    assert "if exchange == BINGX_EXCHANGE:" in body
    assert "bingx_read_only_client(" in body
    assert "BingxCredentials(api_key=credential.api_key, api_secret=credential.api_secret)" in body
    assert "BingxBalanceReader(" in body
    assert body.index("if exchange == BINGX_EXCHANGE:") < body.index("raise InvariantViolation(")


def test_the_balance_refresh_reads_bingx_for_the_owner_with_an_active_key() -> None:
    body = _sliced(
        "async def balance_refresh_reader_for", "async def venue_net_position_reader_for"
    )

    assert "(owner, BINGX_EXCHANGE) in active" in body
    assert "_holds_pool(pool_set.by_key, owner, BINGX_EXCHANGE)" in body
    assert "factories[BINGX_EXCHANGE] = bingx_reader" in body
    assert "BingxBalanceReader(" in body
    assert "credential = await vault.load(owner, BINGX_EXCHANGE)" in body


# --- BX.6.5: BingX becomes tradeable ------------------------------------------------


def test_the_bingx_adapter_is_registered_under_the_dry_run_invariant() -> None:
    body = _sliced("registered: tuple[type[ExchangePort], ...] = (", "for adapter in registered")

    assert "BingxFuturesExchangeAdapter," in body


def test_the_simulated_side_builds_a_bingx_exchange_whatever_the_pools() -> None:
    body = _sliced("fakes_by_exchange = {", "simulated_venues = SimulatedVenues(")

    assert "{BYBIT_EXCHANGE, BINANCE_EXCHANGE, OKX_EXCHANGE, BINGX_EXCHANGE}" in body


def test_the_live_adapters_of_a_user_include_bingx_signed_with_their_own_key() -> None:
    body = _sliced("async def live_adapters_for", "exchanges_by_mode = ExchangesByMode(")

    assert "_vault_credential(vault, user_id, BINGX_EXCHANGE)" in body
    assert "bingx_trade_client(" in body
    assert "BingxCredentials(api_key=bingx.api_key, api_secret=bingx.api_secret)" in body
    assert "adapters.append(BingxFuturesExchangeAdapter(" in body
    # The trade client, never the read-only one: the adapter sends orders.
    adapters_part = body[body.index("_vault_credential(vault, user_id, BINGX_EXCHANGE)") :]
    assert "bingx_read_only_client(" not in adapters_part


def test_the_lazy_position_reader_of_a_user_with_a_bingx_key_and_pool_is_registered() -> None:
    body = _sliced("async def venue_net_position_reader_for", "async def venue_readers_by_mode")

    assert "_holds_pool(pool_set.by_key, owner, BINGX_EXCHANGE)" in body
    assert "(owner, BINGX_EXCHANGE) in active" in body
    assert "BingxVenuePositionReader(" in body
    assert "credential = await vault.load(owner, BINGX_EXCHANGE)" in body
    assert 'BINGX_EXCHANGE, frozenset({"usdt-m"}), bingx_position_reader' in body


def test_bingx_is_a_reconciled_exchange() -> None:
    assert main.BINGX_EXCHANGE in main._RECONCILED_EXCHANGES


def test_the_reconciliation_markets_of_a_user_include_a_bingx_pool_with_an_active_key() -> None:
    bingx_market = ("bingx", "usdt-m", "USDT")

    per_user = main._reconciliation_markets_per_user(
        {(OWNER_ID, bingx_market): object()},  # type: ignore[dict-item]
        frozenset({(OWNER_ID, "bingx")}),
        frozenset({OWNER_ID}),
        warn=False,
    )

    assert per_user == {OWNER_ID: [bingx_market]}


def test_the_public_open_position_marks_wait_for_the_slowest_venue_bingx_included() -> None:
    source = inspect.getsource(main.create_app)
    body = source[source.index("app.state.open_position_marks = PublicOpenPositionMarks(") :]
    body = body[: body.index("api_router")]

    assert "settings.bingx_timeout_seconds" in body


def test_the_reconciled_close_prices_serve_bingx_and_wait_for_it_too() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        bybit_timeout_seconds=3.0,
        binance_timeout_seconds=4.0,
        okx_timeout_seconds=5.0,
        bingx_timeout_seconds=25.0,
        bingx_base_url="https://bingx.example",
    )

    prices = PublicReconciledClosePrices.from_settings(settings)

    assert prices._timeout_seconds == 25.0
    assert prices._base_urls["bingx"] == "https://bingx.example"
    assert "bingx" in prices._marks


class _BingxVault:
    """Hands out a BingX key that names its user."""

    def __init__(self) -> None:
        self.loads: list[tuple[UUID, str]] = []

    async def load(self, user_id: UUID, exchange: str) -> ExchangeCredential:
        self.loads.append((user_id, exchange))
        return ExchangeCredential(
            exchange="bingx",
            label="default",
            api_key=f"bingx-key-of-{str(user_id)[:8]}",
            api_secret="BINGX-WIRING-SECRET",
        )


def _fake_bingx_client(signed_with: list[BingxCredentials]) -> Any:
    @asynccontextmanager
    async def _client(settings: object, credentials: BingxCredentials):  # type: ignore[no-untyped-def]
        signed_with.append(credentials)
        yield object()

    return _client


_SIGNED_AS_OWNER = BingxCredentials(
    api_key=f"bingx-key-of-{str(OWNER_ID)[:8]}",
    api_secret="BINGX-WIRING-SECRET",  # noqa: S106
)


async def test_a_users_bingx_position_reader_is_signed_with_their_own_trade_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The trade client, as OKX's: the reader reads positions and the instrument
    rules the trade client carries, and never sends an order."""
    signed_with: list[BingxCredentials] = []
    monkeypatch.setattr(main, "bingx_trade_client", _fake_bingx_client(signed_with))
    vault = _BingxVault()

    async with AsyncExitStack() as clients:
        readers = await main._user_position_readers(
            vault=vault,  # type: ignore[arg-type]
            clients=clients,
            settings=object(),  # type: ignore[arg-type]
            user_id=OWNER_ID,
            exchanges=["bingx"],
        )

    assert [(reader.exchange, type(reader).__name__) for reader in readers] == [
        ("bingx", "BingxVenuePositionReader")
    ]
    assert vault.loads == [(OWNER_ID, "bingx")]
    assert signed_with == [_SIGNED_AS_OWNER]


async def test_a_users_bingx_fill_reader_is_real_when_keyed_and_degraded_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed_with: list[BingxCredentials] = []
    monkeypatch.setattr(main, "bingx_trade_client", _fake_bingx_client(signed_with))

    class _Settings:
        reconciliation_booking_prepare_page_limit = 10
        reconciliation_booking_prepare_max_pages = 7

    vault = _BingxVault()
    async with AsyncExitStack() as clients:
        keyed = await main._user_fill_readers(
            vault=vault,  # type: ignore[arg-type]
            clients=clients,
            settings=_Settings(),  # type: ignore[arg-type]
            user_id=OWNER_ID,
            keyed=["bingx"],
        )
        unkeyed = await main._user_fill_readers(
            vault=vault,  # type: ignore[arg-type]
            clients=clients,
            settings=_Settings(),  # type: ignore[arg-type]
            user_id=OWNER_ID,
            keyed=[],
        )

    assert {r.exchange: type(r).__name__ for r in keyed} == {
        "bingx": "BingxVenueFillReader",
        "bybit": "_DegradedVenueFillReader",
        "binance": "_DegradedVenueFillReader",
        "okx": "_DegradedVenueFillReader",
    }
    assert {r.exchange: type(r).__name__ for r in unkeyed}["bingx"] == "_DegradedVenueFillReader"
    assert vault.loads == [(OWNER_ID, "bingx")]
    assert signed_with == [_SIGNED_AS_OWNER]


async def test_the_degraded_bingx_fill_reader_claims_bingx_and_raises_a_swallowable_error() -> None:
    [reader] = main._degraded_fill_readers(["bingx"])
    now = datetime(2026, 12, 18, tzinfo=UTC)

    assert (reader.exchange, reader.venues) == ("bingx", frozenset({"usdt-m"}))
    with pytest.raises(VenueFillReadError, match="bingx"):
        await reader.fills_in_window(("bingx", "usdt-m", "USDT"), "STXUSDT", now, now)


