"""TRON payments through TronGrid (paid-plans PP.5c, S7, D22).

``GET /v1/accounts/{address}/transactions/trc20`` lists an account's TRC20 transfers, newest
first, approvals included and every token with them. The shape (confirmed against the live
service on 2026-12-05, see ``tests/billing/infrastructure/trongrid_trc20_sample.json``):

* ``data``: a list of ``{transaction_id, token_info{symbol, address, decimals, name},
  block_timestamp (milliseconds), from, to, type, value}``, ``value`` a string of base units;
* ``success`` and a ``meta`` whose ``fingerprint`` is present only while another page follows.

Asked with ``only_to`` (incoming), ``only_confirmed`` (solidified blocks only: a transfer that
can still be reorganized away is not credited) and the USDT contract, 200 to a page. Even so,
every record is checked again here for the three things a payment needs to be: a ``Transfer``,
of the USDT contract, to the address asked for.

TRON is read per address and keeps no cursor: crediting is idempotent, so reading an
account's history again costs a request and nothing else. One batch is handed over per
address. A transaction that pays the same address twice is ONE payment here, of their sum,
since a payment is identified by ``<transaction id>:<recipient>`` (D22). Each payment is
dated by its record's ``block_timestamp``, so the scan can leave out whatever reached the
address before it was given; a payment that cannot be dated is refused like an unreadable one.

Every request of a read but the first waits ``request_interval_seconds``, and a 429 is waited
out and asked again up to ``retries`` times, each pause twice the last: page after page with
no pause, the free plan answered 429 (seen 2026-12-06).

The key travels in the ``TRON-PRO-API-KEY`` header, so no URL and no error message here can
carry it, and every failure is turned into a ``DepositReadError`` that names the status or the
kind of failure and nothing else.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from strategy_manager.billing.application.scan_deposits import DepositReadError, TransferBatch
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import (
    TRON_USDT_CONTRACT,
    TRON_USDT_DECIMALS,
    IncomingTransfer,
    from_base_units,
)

logger = logging.getLogger(__name__)

#: 200 is TronGrid's own ceiling for a page.
PAGE_LIMIT = 200
#: A history longer than this many pages is cut: it is read newest first, so what is cut is
#: what an earlier run already read, and a stranger sending dust to an address must not be
#: able to keep a whole network from being read.
MAX_PAGES = 10
#: The pause before every request of a read but its first. Page after page with no pause,
#: TronGrid answered 429 on the free plan (seen 2026-12-06).
REQUEST_INTERVAL_SECONDS = 0.5
#: A 429 is waited out this long, doubled on each retry, ``RETRIES`` times before the read
#: fails; the network is then read again on the next run.
RETRY_PAUSE_SECONDS = 2.0
RETRIES = 3


class TronGridReader:
    network = Network.TRON

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.trongrid.io",
        timeout_seconds: float = 15.0,
        max_pages: int = MAX_PAGES,
        transport: httpx.AsyncBaseTransport | None = None,
        request_interval_seconds: float = REQUEST_INTERVAL_SECONDS,
        retry_pause_seconds: float = RETRY_PAUSE_SECONDS,
        retries: int = RETRIES,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._max_pages = max_pages
        self._transport = transport
        self._request_interval_seconds = request_interval_seconds
        self._retry_pause_seconds = retry_pause_seconds
        self._retries = retries
        self._sleep = sleep
        self._requested = False

    async def read(
        self, addresses: Sequence[str], after_block: int | None
    ) -> AsyncIterator[TransferBatch]:
        del after_block  # TRON keeps no cursor
        self._requested = False
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_seconds,
            transport=self._transport,
            headers={"TRON-PRO-API-KEY": self._api_key},
        ) as http:
            for address in addresses:
                yield TransferBatch(tuple(await self._address(http, address)))

    async def _address(self, http: httpx.AsyncClient, address: str) -> list[IncomingTransfer]:
        sums: dict[str, Decimal] = {}
        dates: dict[str, datetime] = {}
        fingerprint: str | None = None
        for page in range(1, self._max_pages + 1):
            body = await self._get(http, address, fingerprint)
            data = body.get("data")
            if not isinstance(data, list):
                raise DepositReadError("TronGrid: the answer has no list of transfers")
            for record in data:
                found = _incoming(record, address)
                if found is not None:
                    tx, amount, at = found
                    sums[tx] = sums.get(tx, Decimal(0)) + amount
                    # One transaction is in one block; the latest is kept all the same.
                    dates[tx] = max(at, dates.get(tx, at))
            fingerprint = _next_fingerprint(body)
            if fingerprint is None:
                break
            if page == self._max_pages:
                logger.warning(
                    "deposit scan: the TRON history of one address is longer than %d pages: "
                    "only the newest were read",
                    self._max_pages,
                )
        return [
            IncomingTransfer(Network.TRON, f"{tx}:{address}", address, amount, None, dates[tx])
            for tx, amount in sums.items()
        ]

    async def _get(
        self, http: httpx.AsyncClient, address: str, fingerprint: str | None
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "only_to": "true",
            "only_confirmed": "true",
            "contract_address": TRON_USDT_CONTRACT,
            "limit": PAGE_LIMIT,
        }
        if fingerprint is not None:
            params["fingerprint"] = fingerprint
        response = await self._request(http, address, params)
        if response.status_code != httpx.codes.OK:
            raise DepositReadError(f"TronGrid answered HTTP {response.status_code}")
        body: Any = None
        readable = True
        try:
            body = response.json()
        except ValueError:
            readable = False
        if not readable:
            raise DepositReadError("TronGrid: the answer is not JSON")
        if not isinstance(body, dict) or body.get("success") is not True:
            raise DepositReadError("TronGrid: the answer is not a successful one")
        return body

    async def _request(
        self, http: httpx.AsyncClient, address: str, params: dict[str, str | int]
    ) -> httpx.Response:
        """One request, spaced from the read's previous one, and a 429 waited out and asked
        again up to ``retries`` times. What it returns last, 429 included, is the caller's."""
        for attempt in range(self._retries + 1):
            if self._requested:
                await self._sleep(self._request_interval_seconds)
            self._requested = True
            # The raise sits outside each ``except``: raised inside it, the library's error
            # would stay in ``__context__``, and its message names the URL.
            failure: str | None = None
            response: httpx.Response | None = None
            try:
                response = await http.get(
                    f"/v1/accounts/{address}/transactions/trc20", params=params
                )
            except httpx.HTTPError as error:
                failure = type(error).__name__
            if response is None:
                raise DepositReadError(f"TronGrid: the request failed ({failure})")
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS or attempt == self._retries:
                return response
            await self._sleep(self._retry_pause_seconds * 2**attempt)
        raise AssertionError("unreachable: the last attempt returns")


def _next_fingerprint(body: dict[str, Any]) -> str | None:
    meta = body.get("meta")
    fingerprint = meta.get("fingerprint") if isinstance(meta, dict) else None
    return fingerprint if isinstance(fingerprint, str) and fingerprint else None


def _incoming(record: object, address: str) -> tuple[str, Decimal, datetime] | None:
    """The transaction id, amount and block time of a USDT ``Transfer`` to ``address``;
    ``None`` for anything else the endpoint lists (approvals, other tokens, other recipients).
    One that is a payment but cannot be read is refused: skipping it would lose the money, and
    undated it could not be told from one that came before its address was given."""
    if not isinstance(record, dict):
        return None
    token = record.get("token_info")
    if (
        record.get("type") != "Transfer"
        or record.get("to") != address
        or not isinstance(token, dict)
        or token.get("address") != TRON_USDT_CONTRACT
    ):
        return None
    tx, value, stamp = record.get("transaction_id"), record.get("value"), record.get(
        "block_timestamp"
    )
    if (
        not isinstance(tx, str)
        or not tx
        or not isinstance(value, str)
        or not (value.isascii() and value.isdigit())
        or not isinstance(stamp, int)
        or isinstance(stamp, bool)
        or stamp < 0
    ):
        raise DepositReadError("TronGrid: a transfer to a deposit address cannot be read")
    at = datetime.fromtimestamp(stamp / 1000, UTC)
    return tx, from_base_units(int(value), TRON_USDT_DECIMALS), at
