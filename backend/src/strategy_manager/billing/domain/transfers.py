"""A transfer of USDT into a deposit address, as a payment reader understands it (paid-plans
PP.5c, S7, D22).

Nothing here knows an explorer or a node: the readers turn what a service answers into
``IncomingTransfer``, and the scan decides what to credit.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from strategy_manager.billing.domain.deposit import Network

#: USDT's contracts and decimals. TRON's has 6 and BNB Chain's 18: the same raw integer is a
#: million times apart, so the decimals travel with the contract and nowhere else.
TRON_USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
BSC_USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
TRON_USDT_DECIMALS = 6
BSC_USDT_DECIMALS = 18

#: ``keccak256("Transfer(address,address,uint256)")``: the first topic of an ERC-20 transfer log.
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


@dataclass(frozen=True, slots=True)
class IncomingTransfer:
    """One confirmed transfer of USDT to ``recipient``. ``tx_id`` is what makes it credit once
    (D22): ``<hash>:<log index>`` on BNB Chain and ``<transaction id>:<recipient>`` on TRON,
    so one transaction paying two users is two payments. ``block`` is where it was found, when
    the network tells. ``at`` is its block's time, which tells a payment from whatever reached
    the address before it was given to anyone."""

    network: Network
    tx_id: str
    recipient: str
    amount: Decimal
    block: int | None
    at: datetime


def from_base_units(raw: int, decimals: int) -> Decimal:
    """``raw`` base units of a token with ``decimals`` decimals, exactly. Built from text:
    ``Decimal`` arithmetic would round 18-decimal amounts to the context's 28 digits."""
    return Decimal(f"{raw}e-{decimals}")


def normalize_address(network: Network, address: str) -> str:
    """The form an address is compared in: a BNB Chain address is hex, whose case carries only
    a checksum, so any case is the same address; a TRON address is Base58 and is compared as
    written."""
    return address.lower() if network is Network.BSC else address
