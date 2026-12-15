"""BingX in the worker's balance reads (bingx BX.3, the read side).

A BingX key is read for its user's pool by the balance sync and by the per-job
balance refresh, signed with that user's own vault key. The sites live inside
``build_worker_runner``, so they are sliced from its source the way
``test_main_okx_wiring`` slices them.
"""

import inspect

from strategy_manager import main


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


def test_bingx_is_not_traded_or_reconciled_yet() -> None:
    """BX.3 is the read side only: no adapter, no position or fill reader."""
    source = inspect.getsource(main)

    assert "BingxFuturesExchangeAdapter" not in source
    assert "_RECONCILED_EXCHANGES = (BYBIT_EXCHANGE, BINANCE_EXCHANGE, OKX_EXCHANGE)" in source
