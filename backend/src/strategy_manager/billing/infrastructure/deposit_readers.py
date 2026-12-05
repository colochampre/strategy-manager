"""The readers the settings allow (paid-plans PP.5c, D22).

A network is read only when BOTH its extended key and its reader's key are set, the same
condition that makes the deposit-address route offer it. An extended key with no reader key
is the one half-configured state that matters: addresses can be given, and nothing would
credit what is sent to them, so it is said on every run instead of read as "off".
"""

import logging

from strategy_manager.billing.application.scan_deposits import DepositReader
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.infrastructure.bsc_reader import NodeRealBscReader
from strategy_manager.billing.infrastructure.tron_reader import TronGridReader
from strategy_manager.shared.config import Settings

logger = logging.getLogger(__name__)


def deposit_readers_from_settings(settings: Settings) -> list[DepositReader]:
    readers: list[DepositReader] = []
    if settings.deposit_xpub_tron and settings.trongrid_api_key:
        readers.append(TronGridReader(settings.trongrid_api_key))
    elif settings.deposit_xpub_tron:
        _unread(Network.TRON, "TRONGRID_API_KEY")
    if settings.deposit_xpub_bsc and settings.nodereal_api_key:
        readers.append(NodeRealBscReader(settings.nodereal_api_key))
    elif settings.deposit_xpub_bsc:
        _unread(Network.BSC, "NODEREAL_API_KEY")
    return readers


def _unread(network: Network, setting: str) -> None:
    logger.warning(
        "deposit scan: %s has an extended key but %s is not set, so its payments are not read",
        network.value,
        setting,
    )
