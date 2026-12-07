"""BNB Chain payments through NodeReal's MegaNode (paid-plans PP.5c, S7, D22).

BNB Chain's own public nodes refuse the log query that finds transfers, and the explorers'
free APIs are gone, so the logs come from NodeReal's JSON-RPC endpoint. Two standard calls:

* ``eth_getBlockByNumber("finalized", false)``: the newest block that cannot be reorganized
  away. A transfer is only read up to it, which is how this reader waits for confirmations.
* ``eth_getLogs`` over a block range: the USDT contract's ``Transfer`` events whose recipient
  (topic 2) is one of the deposit addresses. The topics filter is
  ``[Transfer, null, [recipient, ...]]``, each recipient left-padded to 32 bytes.

The range is read from the block after the cursor up to the finalized one, in chunks of at
most ``chunk_blocks``, and one batch is handed over per chunk, with the chunk's last block,
so the scan moves its cursor chunk by chunk. With no cursor yet the first read starts
``lookback_blocks`` behind the finalized block: a transfer older than that, to an address
given before the scan ever ran, would not be found, which is why the scan only starts once an
address exists. A long list of addresses is asked in groups, since a node may refuse a very
long ``topics`` array.

A payment is ``<transaction hash>:<log index>``: its place in its transaction, so a
transaction paying two addresses is two payments. The amount is the log's ``data``, an
unsigned 256-bit integer of base units, 18 decimals for this token. A log carries no time, so
the block of each transfer found is asked for (``eth_getBlockByNumber``, once per block in a
read) and the transfer is dated by it; the scan leaves out whatever reached an address
before it was given. A block whose time cannot be read stops the read, as a log does.

The key is part of the URL's path, which is NodeReal's way. So this reader never logs a URL,
keeps ``httpx``'s per-request INFO line (which prints it) off, and turns every failure into a
``DepositReadError`` that names the method, the status or the kind of failure and nothing
else, with the key removed from anything the service said.
"""

import logging
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from strategy_manager.billing.application.scan_deposits import DepositReadError, TransferBatch
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import (
    BSC_USDT_CONTRACT,
    BSC_USDT_DECIMALS,
    TRANSFER_TOPIC,
    IncomingTransfer,
    from_base_units,
)
from strategy_manager.shared.infrastructure.http_logging import silence_http_client_info_logs

logger = logging.getLogger(__name__)

#: Blocks asked per ``eth_getLogs``.
CHUNK_BLOCKS = 2000
#: How far behind the finalized block the very first read starts. BNB Chain's blocks are
#: under 3 seconds apart, so this is about a day and a half at the longest.
LOOKBACK_BLOCKS = 200_000
ADDRESSES_PER_QUERY = 200

_WORD = re.compile(r"0x[0-9a-fA-F]{64}")
_MESSAGE_LIMIT = 200


@dataclass(frozen=True, slots=True)
class _Transfer:
    """A transfer as its log tells it: everything but its time, which is its block's."""

    tx_id: str
    recipient: str
    amount: Decimal
    block: int


class NodeRealBscReader:
    network = Network.BSC

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://bsc-mainnet.nodereal.io/v1",
        timeout_seconds: float = 20.0,
        chunk_blocks: int = CHUNK_BLOCKS,
        lookback_blocks: int = LOOKBACK_BLOCKS,
        addresses_per_query: int = ADDRESSES_PER_QUERY,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # httpx prints "HTTP Request: POST <url>" at INFO, and this URL carries the key.
        silence_http_client_info_logs()
        self._api_key = api_key
        self._url = f"{base_url}/{api_key}"
        self._timeout_seconds = timeout_seconds
        self._chunk_blocks = chunk_blocks
        self._lookback_blocks = lookback_blocks
        self._addresses_per_query = addresses_per_query
        self._transport = transport
        self._calls = 0

    async def read(
        self, addresses: Sequence[str], after_block: int | None
    ) -> AsyncIterator[TransferBatch]:
        kind = ""
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, transport=self._transport
            ) as http:
                finalized = await self._finalized(http)
                if after_block is None:
                    start = max(0, finalized - self._lookback_blocks)
                else:
                    start = after_block + 1
                times: dict[int, datetime] = {}
                while start <= finalized:
                    end = min(start + self._chunk_blocks - 1, finalized)
                    transfers: list[_Transfer] = []
                    for first in range(0, len(addresses), self._addresses_per_query):
                        group = addresses[first : first + self._addresses_per_query]
                        transfers += await self._transfers(http, start, end, group)
                    dated = [await self._dated(http, t, times) for t in transfers]
                    yield TransferBatch(tuple(dated), through_block=end)
                    start = end + 1
        except DepositReadError:
            raise
        except Exception as error:
            kind = type(error).__name__
        else:
            return
        # Raised outside the ``except``, so the original error is not kept in ``__context__``.
        raise DepositReadError(f"BNB Chain: unexpected {kind}")

    async def _call(self, http: httpx.AsyncClient, method: str, params: list[Any]) -> Any:
        self._calls += 1
        # The raise sits outside each ``except``: raised inside it, the library's error would
        # stay in ``__context__``, and its message names the URL, which holds the key.
        failure: str | None = None
        response: httpx.Response | None = None
        try:
            response = await http.post(
                self._url,
                json={"jsonrpc": "2.0", "id": self._calls, "method": method, "params": params},
            )
        except httpx.HTTPError as error:
            failure = type(error).__name__
        if response is None:
            raise DepositReadError(f"BNB Chain {method}: the request failed ({failure})")
        if response.status_code != httpx.codes.OK:
            raise DepositReadError(f"BNB Chain {method}: HTTP {response.status_code}")
        body: Any = None
        readable = True
        try:
            body = response.json()
        except ValueError:
            readable = False
        if not readable:
            raise DepositReadError(f"BNB Chain {method}: the answer is not JSON")
        if not isinstance(body, dict):
            raise DepositReadError(f"BNB Chain {method}: the answer is not an object")
        error_body = body.get("error")
        if error_body is not None:
            code, message = (
                (error_body.get("code"), error_body.get("message"))
                if isinstance(error_body, dict)
                else (None, None)
            )
            said = self._redacted(str(message))[:_MESSAGE_LIMIT]
            raise DepositReadError(f"BNB Chain {method}: JSON-RPC error {code}: {said}")
        return body.get("result")

    def _redacted(self, text: str) -> str:
        return text.replace(self._api_key, "***")

    async def _finalized(self, http: httpx.AsyncClient) -> int:
        block = await self._call(http, "eth_getBlockByNumber", ["finalized", False])
        number = block.get("number") if isinstance(block, dict) else None
        return _hex_int(number, "the finalized block's number", "eth_getBlockByNumber")

    async def _dated(
        self, http: httpx.AsyncClient, transfer: _Transfer, times: dict[int, datetime]
    ) -> IncomingTransfer:
        """``transfer`` with its block's time. A log carries none, so the block is asked for,
        once per block in a read."""
        block = transfer.block
        if block not in times:
            method = "eth_getBlockByNumber"
            found = await self._call(http, method, [hex(block), False])
            if not isinstance(found, dict) or _hex_int(
                found.get("number"), "a block's number", method
            ) != block:
                raise DepositReadError(f"BNB Chain {method}: the block asked for is not the one")
            stamp = _hex_int(found.get("timestamp"), "a block's time", method)
            times[block] = datetime.fromtimestamp(stamp, UTC)
        return IncomingTransfer(
            Network.BSC, transfer.tx_id, transfer.recipient, transfer.amount, block, times[block]
        )

    async def _transfers(
        self, http: httpx.AsyncClient, start: int, end: int, group: Sequence[str]
    ) -> list[_Transfer]:
        logs = await self._call(
            http,
            "eth_getLogs",
            [
                {
                    "fromBlock": hex(start),
                    "toBlock": hex(end),
                    "address": BSC_USDT_CONTRACT,
                    "topics": [TRANSFER_TOPIC, None, [_padded(a) for a in group]],
                }
            ],
        )
        if not isinstance(logs, list):
            raise DepositReadError("BNB Chain eth_getLogs: the result is not a list")
        found = (_transfer(log) for log in logs)
        return [transfer for transfer in found if transfer is not None]


def _padded(address: str) -> str:
    """An address as an indexed event topic: 32 bytes, the address in the last 20."""
    return "0x" + "0" * 24 + address.removeprefix("0x").lower()


def _hex_int(value: object, what: str, method: str) -> int:
    if isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]+", value):
        return int(value, 16)
    raise DepositReadError(f"BNB Chain {method}: {what} cannot be read")


def _transfer(log: object) -> _Transfer | None:
    """The USDT transfer a log is, ``None`` for any other log (another contract, another
    event, an NFT's transfer, or one a reorganization removed). A USDT transfer that cannot
    be read is refused, never skipped: skipping it would lose the money."""
    if not isinstance(log, dict):
        raise DepositReadError("BNB Chain eth_getLogs: a log is not an object")
    topics = log.get("topics")
    if (
        str(log.get("address", "")).lower() != BSC_USDT_CONTRACT.lower()
        or not isinstance(topics, list)
        or len(topics) != 3
        or str(topics[0]).lower() != TRANSFER_TOPIC
        or log.get("removed") is True
    ):
        return None
    data, recipient, tx = log.get("data"), topics[2], log.get("transactionHash")
    if (
        not isinstance(data, str)
        or not _WORD.fullmatch(data)
        or not isinstance(recipient, str)
        or not _WORD.fullmatch(recipient)
        or not isinstance(tx, str)
        or not tx
    ):
        raise DepositReadError("BNB Chain eth_getLogs: a transfer cannot be read")
    method = "eth_getLogs"
    index = _hex_int(log.get("logIndex"), "a log's index", method)
    block = _hex_int(log.get("blockNumber"), "a log's block", method)
    return _Transfer(
        tx_id=f"{tx}:{index}",
        recipient="0x" + recipient[-40:].lower(),
        amount=from_base_units(int(data, 16), BSC_USDT_DECIMALS),
        block=block,
    )
