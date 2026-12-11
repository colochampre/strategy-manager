"""OKX in the worker's balance reads (okx OKX.3, the read side).

An OKX key is read for its user's pool by the balance sync and by the per-job
balance refresh, signed with that user's own vault key and its passphrase. The
sites live inside ``build_worker_runner``, so they are sliced from its source
the way ``test_main_degraded_exchanges`` slices them; the credential mapping is
a module function and is called.
"""

import inspect

import pytest

from strategy_manager import main
from strategy_manager.accounts.domain.exchange_credential import ExchangeCredential
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.okx.signer import OkxCredentials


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

    assert "for exchange in (BYBIT_EXCHANGE, BINANCE_EXCHANGE, OKX_EXCHANGE):" in body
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
