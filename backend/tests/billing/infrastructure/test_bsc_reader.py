"""``NodeRealBscReader`` against the standard Ethereum JSON-RPC shapes (paid-plans PP.5c, S7, D22).

NodeReal is not called: it needs the owner's key. What is pinned is the standard JSON-RPC
answer of ``eth_getBlockByNumber`` and ``eth_getLogs``, which ``scripts/check_deposit_readers.py``
confirms against the live service once the key is set. The transport is a
``httpx.MockTransport``, and the key shows up in the URL only, as NodeReal wants it.
"""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from strategy_manager.billing.application.scan_deposits import DepositReadError, TransferBatch
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import (
    BSC_USDT_CONTRACT,
    TRANSFER_TOPIC,
    IncomingTransfer,
)
from strategy_manager.billing.infrastructure.bsc_reader import NodeRealBscReader

KEY = "nodereal-secret-key-0000"
ADDRESS = "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01"
OTHER = "0x1111111111111111111111111111111111111111"
SENDER = "0x2222222222222222222222222222222222222222"
HASH_A = "0x" + "a1" * 32
HASH_B = "0x" + "b2" * 32
APPROVAL_TOPIC = "0x8c5be1e5ebec7d5bd14f71427d1e84f3dd0314c0f7b2291e5b200ac8c7c3b925"

Handler = Callable[[dict[str, Any]], Any]


def _topic(address: str) -> str:
    return "0x" + "0" * 24 + address[2:].lower()


def _data(raw: int) -> str:
    return "0x" + f"{raw:064x}"


def _block_time(number: int) -> int:
    """The test chain's clock: block 0 at 2026-12-05 00:00 UTC, one block every 3 seconds."""
    return 1796428800 + 3 * number


def _at(number: int) -> datetime:
    return datetime.fromtimestamp(_block_time(number), UTC)


def _log(
    *,
    tx: str = HASH_A,
    index: int = 0,
    to: str = ADDRESS,
    raw: int = 10 * 10**18,
    block: int = 100,
    contract: str = BSC_USDT_CONTRACT,
    topic0: str = TRANSFER_TOPIC,
    removed: bool = False,
    topics: list[str] | None = None,
    data: str | None = None,
) -> dict[str, Any]:
    return {
        "address": contract.lower(),
        "topics": topics if topics is not None else [topic0, _topic(SENDER), _topic(to)],
        "data": data if data is not None else _data(raw),
        "blockNumber": hex(block),
        "transactionHash": tx,
        "transactionIndex": "0x3",
        "blockHash": "0x" + "cc" * 32,
        "logIndex": hex(index),
        "removed": removed,
    }


class Node:
    """A JSON-RPC endpoint: records each call and answers from ``finalized`` and ``logs``."""

    def __init__(
        self,
        finalized: int,
        logs: Callable[[int, int], list[dict[str, Any]]] | None = None,
        block: Callable[[int], dict[str, Any]] | None = None,
    ):
        self.finalized = finalized
        self.logs = logs or (lambda start, end: [])
        self.block = block or (
            lambda number: {"number": hex(number), "timestamp": hex(_block_time(number))}
        )
        self.requests: list[httpx.Request] = []
        self.calls: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        call = json.loads(request.content)
        self.calls.append(call)
        if call["method"] == "eth_getBlockByNumber" and call["params"][0] == "finalized":
            result: Any = {"number": hex(self.finalized), "hash": "0x" + "dd" * 32}
        elif call["method"] == "eth_getBlockByNumber":
            result = self.block(int(call["params"][0], 16))
        else:
            window = call["params"][0]
            result = self.logs(int(window["fromBlock"], 16), int(window["toBlock"], 16))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": call["id"], "result": result})

    def log_windows(self) -> list[tuple[int, int]]:
        return [
            (int(c["params"][0]["fromBlock"], 16), int(c["params"][0]["toBlock"], 16))
            for c in self.calls
            if c["method"] == "eth_getLogs"
        ]


def _reader(handler: Any, **options: Any) -> NodeRealBscReader:
    return NodeRealBscReader(KEY, transport=httpx.MockTransport(handler), **options)


async def _read(
    reader: NodeRealBscReader, addresses: list[str], after: int | None = None
) -> list[TransferBatch]:
    return [batch async for batch in reader.read(addresses, after)]


async def test_it_asks_the_finalized_block_first_and_then_for_logs_of_the_usdt_contract() -> None:
    node = Node(finalized=1000)

    await _read(_reader(node), [ADDRESS], after=990)

    first, second = node.calls
    assert (first["method"], first["params"]) == ("eth_getBlockByNumber", ["finalized", False])
    assert second["method"] == "eth_getLogs"
    assert second["params"] == [
        {
            "fromBlock": hex(991),
            "toBlock": hex(1000),
            "address": "0x55d398326f99059fF775485246999027B3197955",
            "topics": [TRANSFER_TOPIC, None, [_topic(ADDRESS)]],
        }
    ]
    assert all(r.url.path == f"/v1/{KEY}" and r.method == "POST" for r in node.requests)


async def test_a_transfer_is_read_with_its_amount_recipient_and_place_in_its_transaction() -> None:
    node = Node(1000, lambda a, b: [_log(tx=HASH_A, index=10, raw=2_500_000_000_000_000_000)])

    [batch] = await _read(_reader(node), [ADDRESS], after=990)

    assert batch.through_block == 1000
    assert batch.transfers == (
        IncomingTransfer(
            Network.BSC, f"{HASH_A}:10", ADDRESS.lower(), Decimal("2.5"), 100, _at(100)
        ),
    )


async def test_a_transfer_is_dated_by_its_block_and_each_block_is_asked_once() -> None:
    # A log carries no time, so its block is asked for: once, however many transfers it holds.
    node = Node(
        1000,
        lambda a, b: [
            _log(tx=HASH_A, index=1, block=100),
            _log(tx=HASH_B, index=2, block=100),
            _log(tx=HASH_B, index=3, block=105),
        ],
    )

    [batch] = await _read(_reader(node), [ADDRESS], after=990)

    assert [t.at for t in batch.transfers] == [_at(100), _at(100), _at(105)]
    asked = [
        c["params"]
        for c in node.calls
        if c["method"] == "eth_getBlockByNumber" and c["params"][0] != "finalized"
    ]
    assert asked == [[hex(100), False], [hex(105), False]]


async def test_a_chunk_with_no_transfer_asks_for_no_block() -> None:
    node = Node(1000)

    await _read(_reader(node), [ADDRESS], after=990)

    assert [c["method"] for c in node.calls] == ["eth_getBlockByNumber", "eth_getLogs"]


@pytest.mark.parametrize(
    "block",
    [
        {"number": hex(100)},
        {"number": hex(100), "timestamp": "soon"},
        {"number": hex(101), "timestamp": hex(_block_time(101))},
        None,
    ],
)
async def test_a_block_whose_time_cannot_be_read_is_refused(block: Any) -> None:
    # Undated, a transfer could be neither credited nor told apart from one that came before
    # its address was given, so the read stops loudly instead.
    node = Node(1000, lambda a, b: [_log(block=100)], block=lambda number: block)

    with pytest.raises(DepositReadError, match="eth_getBlockByNumber"):
        await _read(_reader(node), [ADDRESS], after=990)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1, "0.000000000000000001"),
        (10**18, "1"),
        (10 * 10**18 + 1, "10.000000000000000001"),
        (123_456_789 * 10**12, "123.456789"),
    ],
)
async def test_the_amount_is_eighteen_decimals_exactly(raw: int, expected: str) -> None:
    node = Node(1000, lambda a, b: [_log(raw=raw)])

    [batch] = await _read(_reader(node), [ADDRESS], after=990)

    assert batch.transfers[0].amount == Decimal(expected)


async def test_logs_that_are_not_a_transfer_of_usdt_are_ignored() -> None:
    logs = [
        _log(tx=HASH_A, index=0, contract=OTHER),  # another token's transfer
        _log(tx=HASH_A, index=1, topic0=APPROVAL_TOPIC),  # an approval
        _log(tx=HASH_A, index=2, removed=True),  # reorganized away
        _log(  # an ERC-721 style transfer: the value is indexed too
            tx=HASH_A, index=3, topics=[TRANSFER_TOPIC, _topic(SENDER), _topic(ADDRESS), _data(1)]
        ),
        _log(tx=HASH_B, index=4),  # the one that counts
    ]
    node = Node(1000, lambda a, b: logs)

    [batch] = await _read(_reader(node), [ADDRESS], after=990)

    assert [t.tx_id for t in batch.transfers] == [f"{HASH_B}:4"]


async def test_one_transaction_paying_two_addresses_gives_two_transfers_told_apart_by_place() -> (
    None
):
    logs = [
        _log(tx=HASH_A, index=5, to=ADDRESS, raw=10**18),
        _log(tx=HASH_A, index=6, to=OTHER, raw=2 * 10**18),
    ]
    node = Node(1000, lambda a, b: logs)

    [batch] = await _read(_reader(node), [ADDRESS, OTHER], after=990)

    assert [(t.tx_id, t.recipient, t.amount) for t in batch.transfers] == [
        (f"{HASH_A}:5", ADDRESS.lower(), Decimal("1")),
        (f"{HASH_A}:6", OTHER, Decimal("2")),
    ]


async def test_the_range_is_read_in_bounded_chunks_each_with_its_own_through_block() -> None:
    node = Node(finalized=5000)

    batches = await _read(_reader(node, chunk_blocks=2000), [ADDRESS], after=999)

    assert node.log_windows() == [(1000, 2999), (3000, 4999), (5000, 5000)]
    assert [b.through_block for b in batches] == [2999, 4999, 5000]


async def test_with_no_cursor_the_first_read_starts_a_bounded_lookback_behind_finalized() -> (
    None
):
    node = Node(finalized=1000)

    batches = await _read(_reader(node, lookback_blocks=300), [ADDRESS], after=None)

    assert node.log_windows() == [(700, 1000)]
    assert [b.through_block for b in batches] == [1000]


async def test_a_lookback_longer_than_the_chain_starts_at_the_genesis_block() -> None:
    node = Node(finalized=50)

    await _read(_reader(node, lookback_blocks=300), [ADDRESS], after=None)

    assert node.log_windows() == [(0, 50)]


@pytest.mark.parametrize("after", [1000, 1500])
async def test_nothing_new_finalized_asks_for_no_logs_and_hands_over_nothing(after: int) -> None:
    node = Node(finalized=1000)

    batches = await _read(_reader(node), [ADDRESS], after=after)

    assert batches == []
    assert [c["method"] for c in node.calls] == ["eth_getBlockByNumber"]


async def test_many_addresses_are_asked_for_in_groups_and_one_chunk_is_one_batch() -> None:
    addresses = [f"0x{i:040x}" for i in range(1, 6)]
    node = Node(1000)

    batches = await _read(_reader(node, addresses_per_query=2), addresses, after=990)

    logs_calls = [c for c in node.calls if c["method"] == "eth_getLogs"]
    assert [len(c["params"][0]["topics"][2]) for c in logs_calls] == [2, 2, 1]
    assert [b.through_block for b in batches] == [1000]


async def test_a_json_rpc_error_names_the_method_and_code_and_never_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32005, "message": f"limit {KEY}"}},
        )

    with pytest.raises(DepositReadError) as error:
        await _read(_reader(handler), [ADDRESS], after=1)

    assert "eth_getBlockByNumber" in str(error.value)
    assert "-32005" in str(error.value)
    assert KEY not in str(error.value)


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_an_http_refusal_names_the_status_and_no_key(status: int) -> None:
    with pytest.raises(DepositReadError) as error:
        await _read(_reader(lambda request: httpx.Response(status)), [ADDRESS], after=1)

    assert str(status) in str(error.value)
    assert KEY not in str(error.value)


@pytest.mark.parametrize(
    "answer",
    [
        {"result": None},
        {"result": {"number": "not-hex"}},
        {"result": {}},
        {"result": "0x10"},
    ],
    ids=["null-block", "bad-number", "no-number", "not-a-block"],
)
async def test_a_finalized_block_it_cannot_read_is_refused(answer: dict[str, Any]) -> None:
    with pytest.raises(DepositReadError):
        await _read(_reader(lambda r: httpx.Response(200, json=answer)), [ADDRESS], after=1)


async def test_logs_it_cannot_read_are_refused_and_so_is_a_transfer_with_unreadable_data() -> None:
    not_a_list = Node(1000, lambda a, b: {"oops": 1})  # type: ignore[arg-type, return-value]
    with pytest.raises(DepositReadError):
        await _read(_reader(not_a_list), [ADDRESS], after=990)

    bad_data = Node(1000, lambda a, b: [_log(data="0xnothex")])
    with pytest.raises(DepositReadError):
        await _read(_reader(bad_data), [ADDRESS], after=990)


async def test_a_failure_of_the_connection_carries_no_key_whatever_the_library_says() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(DepositReadError) as error:
        await _read(_reader(handler), [ADDRESS], after=1)

    assert KEY not in str(error.value)
    assert "ConnectError" in str(error.value)


async def test_the_error_keeps_no_trace_of_the_library_error_that_held_the_key() -> None:
    # ``from None`` hides the original error from a traceback but keeps it in __context__,
    # where a logger or a debugger that walks the chain would print the keyed URL.
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} with {KEY}")

    with pytest.raises(DepositReadError) as error:
        await _read(_reader(handler), [ADDRESS], after=1)

    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert KEY not in str(error.value)
    assert KEY not in repr(error.value)


async def test_the_key_appears_in_no_log_line_on_a_read_or_a_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # httpx logs "HTTP Request: POST <url>" at INFO, and the URL carries the key: the reader
    # must keep that line out of the log whatever the process's own logging setup is.
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    with caplog.at_level(logging.DEBUG):
        await _read(_reader(Node(1000, lambda a, b: [_log()])), [ADDRESS], after=990)
        with pytest.raises(DepositReadError):
            await _read(_reader(lambda r: httpx.Response(500)), [ADDRESS], after=1)

    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(KEY not in str(record.args) for record in caplog.records)
