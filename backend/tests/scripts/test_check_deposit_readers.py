"""``scripts/check_deposit_readers.py``: what the owner runs on the server once the reader keys
are set, to see that each network's reader understands the live service before a user pays
(paid-plans PP.5c, D22).

The readers are fakes here: nothing reaches the network. The script prints counts, amounts and
block numbers, and never a key or a URL.
"""

from collections.abc import AsyncIterator, Sequence
from decimal import Decimal

import check_deposit_readers as script

from strategy_manager.billing.application.scan_deposits import DepositReadError, TransferBatch
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import IncomingTransfer

ADDRESS = "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01"
SECRET = "reader-secret-key-0000"


class _Reader:
    def __init__(
        self,
        network: Network,
        batches: list[TransferBatch],
        fails: Exception | None = None,
    ) -> None:
        self.network = network
        self._batches = batches
        self._fails = fails
        self.asked: list[tuple[list[str], int | None]] = []

    async def read(
        self, addresses: Sequence[str], after_block: int | None
    ) -> AsyncIterator[TransferBatch]:
        self.asked.append((list(addresses), after_block))
        if self._fails is not None:
            raise self._fails
        for batch in self._batches:
            yield batch


def _bsc(amount: str, block: int, n: int) -> IncomingTransfer:
    return IncomingTransfer(Network.BSC, f"0xhash:{n}", ADDRESS.lower(), Decimal(amount), block)


async def test_a_bnb_chain_read_prints_the_counts_amounts_blocks_and_confirmations() -> None:
    reader = _Reader(
        Network.BSC,
        [
            TransferBatch((_bsc("10", 900, 0), _bsc("2.5", 950, 1)), through_block=1000),
            TransferBatch((), through_block=1500),
        ],
    )

    lines, ok = await script.check(reader, ADDRESS, after_block=500)
    text = "\n".join(lines)

    assert ok
    assert reader.asked == [([ADDRESS], 500)]
    assert "BSC" in text
    assert "2 transfers" in text
    assert "12.5" in text  # their total
    assert "finalized block 1500" in text
    assert "block 900" in text and "block 950" in text
    assert "600 blocks" in text and "550 blocks" in text  # the confirmations of each


async def test_a_tron_read_prints_the_count_and_the_amounts_and_says_only_confirmed_are_read() -> (
    None
):
    transfer = IncomingTransfer(Network.TRON, "tx:T1", "T1", Decimal("30"), None)
    reader = _Reader(Network.TRON, [TransferBatch((transfer,))])

    lines, ok = await script.check(reader, "T1", after_block=None)
    text = "\n".join(lines)

    assert ok
    assert "TRON" in text and "1 transfer" in text and "30" in text
    assert "confirmed" in text


async def test_a_read_with_nothing_to_find_says_so_and_is_not_a_failure() -> None:
    reader = _Reader(Network.TRON, [TransferBatch(())])

    lines, ok = await script.check(reader, "T1", after_block=None)

    assert ok
    assert "0 transfers" in "\n".join(lines)


async def test_a_failure_prints_what_the_reader_said_and_the_run_fails() -> None:
    reader = _Reader(Network.BSC, [], fails=DepositReadError("BNB Chain eth_getLogs: HTTP 401"))

    lines, ok = await script.check(reader, ADDRESS, after_block=None)

    assert not ok
    assert "HTTP 401" in "\n".join(lines)


def test_a_network_whose_key_is_not_set_is_reported_and_no_key_is_ever_printed() -> None:
    class _Settings:
        trongrid_api_key = SECRET
        nodereal_api_key = None

    readers, notes = script.readers_for(_Settings())  # type: ignore[arg-type]

    assert [r.network for r in readers] == [Network.TRON]
    assert any("BSC" in note and "NODEREAL_API_KEY" in note for note in notes)
    assert all(SECRET not in note for note in notes)


async def test_an_unexpected_failure_prints_only_its_kind_never_its_message() -> None:
    reader = _Reader(Network.BSC, [], fails=ValueError(f"https://node.example/v1/{SECRET}"))

    lines, ok = await script.check(reader, ADDRESS, after_block=None)

    assert not ok
    assert "ValueError" in "\n".join(lines)
    assert SECRET not in "\n".join(lines)
