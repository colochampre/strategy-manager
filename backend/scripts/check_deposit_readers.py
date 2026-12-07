"""Check the payment readers against the live services (paid-plans PP.5c, D22).

Run by the owner ON THE SERVER, once ``TRONGRID_API_KEY`` and ``NODEREAL_API_KEY`` are set
and before a user pays::

    cd backend && uv run python scripts/check_deposit_readers.py \
        [--tron-address ADDR] [--bsc-address ADDR] [--lookback BLOCKS]

It reads ONE known public address on each network through the production readers, the very
classes the ``deposit.scan`` job uses, and prints what each understood: how many USDT
transfers, their amounts, and for BNB Chain the block of each, the finalized block the read
went up to and how many blocks of confirmation each transfer has. That confirms the payload
shapes against the live services, which the unit tests could only mimic.

The defaults are the USDT contract of each network: a public address that tokens are sent to.
It may have few or no incoming transfers; pass the address of a busy public wallet (an
exchange's hot wallet, say) to see more. BNB Chain is read ``--lookback`` blocks back (20000
by default, about half a day). It touches no database and credits nothing.

It prints counts, amounts and block numbers only: never a key, a URL or a transaction. A
network whose key is not set is said so and skipped.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from strategy_manager.billing.application.scan_deposits import DepositReader, DepositReadError
from strategy_manager.billing.domain.transfers import (
    BSC_USDT_CONTRACT,
    TRON_USDT_CONTRACT,
    IncomingTransfer,
)
from strategy_manager.billing.infrastructure.bsc_reader import NodeRealBscReader
from strategy_manager.billing.infrastructure.tron_reader import TronGridReader
from strategy_manager.shared.config import get_settings

DEFAULT_LOOKBACK_BLOCKS = 20_000
SHOWN = 10


class _Keys(Protocol):
    trongrid_api_key: str | None
    nodereal_api_key: str | None


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _plain(amount: Decimal) -> str:
    """``amount`` without trailing zeros or an exponent: ``0E-18`` is ``0``, and 335 with
    eighteen decimal zeros is ``335``."""
    return f"{amount.normalize():f}"


async def check(
    reader: DepositReader, address: str, after_block: int | None
) -> tuple[list[str], bool]:
    """What ``reader`` understood of ``address``, and whether it could read at all."""
    name = reader.network.value
    transfers: list[IncomingTransfer] = []
    finalized: int | None = None
    try:
        async for batch in reader.read([address], after_block):
            transfers += batch.transfers
            if batch.through_block is not None:
                finalized = batch.through_block
    except DepositReadError as error:
        return [f"{name}: FAILED: {error}"], False
    except Exception as error:
        # Only the kind of failure: a message may name a URL, and a URL may hold a key.
        return [f"{name}: FAILED: unexpected {type(error).__name__}"], False

    total = sum((t.amount for t in transfers), Decimal(0))
    lines = [
        f"{name}: {_plural(len(transfers), 'transfer')} of USDT, {_plain(total)} USDT in all"
    ]
    if finalized is not None:
        lines.append(f"  finalized block {finalized}")
    else:
        lines.append("  only confirmed transfers are returned by the service")
    for transfer in transfers[:SHOWN]:
        line = f"  {_plain(transfer.amount)} USDT on {transfer.at:%Y-%m-%d %H:%M:%S} UTC"
        if transfer.block is not None:
            line += f" at block {transfer.block}"
            if finalized is not None:
                line += f", {finalized - transfer.block} blocks before the finalized one"
        lines.append(line)
    if len(transfers) > SHOWN:
        lines.append(f"  ... and {len(transfers) - SHOWN} more")
    return lines, True


def readers_for(
    settings: _Keys, lookback_blocks: int = DEFAULT_LOOKBACK_BLOCKS
) -> tuple[list[DepositReader], list[str]]:
    """The production readers whose key is set, and a note for each that is not."""
    readers: list[DepositReader] = []
    notes: list[str] = []
    if settings.trongrid_api_key:
        readers.append(TronGridReader(settings.trongrid_api_key))
    else:
        notes.append("TRON: TRONGRID_API_KEY is not set, so it is not checked")
    if settings.nodereal_api_key:
        readers.append(
            NodeRealBscReader(settings.nodereal_api_key, lookback_blocks=lookback_blocks)
        )
    else:
        notes.append("BSC: NODEREAL_API_KEY is not set, so it is not checked")
    return readers, notes


async def run(args: argparse.Namespace) -> int:
    readers, notes = readers_for(get_settings(), args.lookback)
    lines = list(notes)
    ok = bool(readers)
    for reader in readers:
        address = args.tron_address if reader.network.value == "TRON" else args.bsc_address
        found, read = await check(reader, address, None)
        lines += found
        ok = ok and read
    print("\n".join(lines))
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--tron-address", default=TRON_USDT_CONTRACT)
    parser.add_argument("--bsc-address", default=BSC_USDT_CONTRACT)
    parser.add_argument("--lookback", type=int, default=DEFAULT_LOOKBACK_BLOCKS)
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
