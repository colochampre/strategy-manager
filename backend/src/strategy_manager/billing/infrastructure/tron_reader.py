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
since a payment is identified by ``<transaction id>:<recipient>`` (D22).

The key travels in the ``TRON-PRO-API-KEY`` header, so no URL and no error message here can
carry it, and every failure is turned into a ``DepositReadError`` that names the status or the
kind of failure and nothing else.
"""

import logging
from collections.abc import AsyncIterator, Sequence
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


class TronGridReader:
    network = Network.TRON

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.trongrid.io",
        timeout_seconds: float = 15.0,
        max_pages: int = MAX_PAGES,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._max_pages = max_pages
        self._transport = transport

    async def read(
        self, addresses: Sequence[str], after_block: int | None
    ) -> AsyncIterator[TransferBatch]:
        del after_block  # TRON keeps no cursor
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
        fingerprint: str | None = None
        for page in range(1, self._max_pages + 1):
            body = await self._get(http, address, fingerprint)
            data = body.get("data")
            if not isinstance(data, list):
                raise DepositReadError("TronGrid: the answer has no list of transfers")
            for record in data:
                found = _incoming(record, address)
                if found is not None:
                    sums[found[0]] = sums.get(found[0], Decimal(0)) + found[1]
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
            IncomingTransfer(Network.TRON, f"{tx}:{address}", address, amount, None)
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
        # The raise sits outside each ``except``: raised inside it, the library's error would
        # stay in ``__context__``, and its message names the URL.
        failure: str | None = None
        response: httpx.Response | None = None
        try:
            response = await http.get(f"/v1/accounts/{address}/transactions/trc20", params=params)
        except httpx.HTTPError as error:
            failure = type(error).__name__
        if response is None:
            raise DepositReadError(f"TronGrid: the request failed ({failure})")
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


def _next_fingerprint(body: dict[str, Any]) -> str | None:
    meta = body.get("meta")
    fingerprint = meta.get("fingerprint") if isinstance(meta, dict) else None
    return fingerprint if isinstance(fingerprint, str) and fingerprint else None


def _incoming(record: object, address: str) -> tuple[str, Decimal] | None:
    """The transaction id and amount of a USDT ``Transfer`` to ``address``; ``None`` for
    anything else the endpoint lists (approvals, other tokens, other recipients). One that is
    a payment but cannot be read is refused: skipping it would lose the money."""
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
    tx, value = record.get("transaction_id"), record.get("value")
    if (
        not isinstance(tx, str)
        or not tx
        or not isinstance(value, str)
        or not (value.isascii() and value.isdigit())
    ):
        raise DepositReadError("TronGrid: a transfer to a deposit address cannot be read")
    return tx, from_base_units(int(value), TRON_USDT_DECIMALS)
