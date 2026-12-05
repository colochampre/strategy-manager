"""Which networks the scan reads (paid-plans PP.5c, D22): the ones whose extended key AND
reader key are both set, exactly the networks the deposit-address route offers."""

import logging
from typing import Any

import pytest

from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.infrastructure.bsc_reader import NodeRealBscReader
from strategy_manager.billing.infrastructure.deposit_readers import deposit_readers_from_settings
from strategy_manager.billing.infrastructure.tron_reader import TronGridReader
from strategy_manager.shared.config import Settings

XPUB = "xpub-not-parsed-here"
TRON_KEY = "tron-reader-secret-key-0000"
BSC_KEY = "bsc-reader-secret-key-0000"


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_both_networks_are_read_when_both_are_fully_configured() -> None:
    readers = deposit_readers_from_settings(
        _settings(
            deposit_xpub_tron=XPUB,
            deposit_xpub_bsc=XPUB,
            trongrid_api_key=TRON_KEY,
            nodereal_api_key=BSC_KEY,
        )
    )

    assert [type(r) for r in readers] == [TronGridReader, NodeRealBscReader]
    assert [r.network for r in readers] == [Network.TRON, Network.BSC]


def test_a_network_with_an_extended_key_and_no_reader_key_is_not_read_and_is_said_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        readers = deposit_readers_from_settings(
            _settings(deposit_xpub_tron=XPUB, deposit_xpub_bsc=XPUB, nodereal_api_key=BSC_KEY)
        )

    assert [r.network for r in readers] == [Network.BSC]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("TRON" in r.getMessage() for r in warnings)
    assert all(BSC_KEY not in r.getMessage() for r in caplog.records)


def test_a_reader_key_without_an_extended_key_reads_nothing() -> None:
    readers = deposit_readers_from_settings(
        _settings(trongrid_api_key=TRON_KEY, nodereal_api_key=BSC_KEY)
    )

    assert readers == []


def test_nothing_configured_reads_nothing_and_does_not_warn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        readers = deposit_readers_from_settings(_settings())

    assert readers == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
