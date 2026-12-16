"""Builds configured BingX clients.

Credentials are passed in, never read here: the user's vault key is the only
source (CLAUDE.md rule 8). Every client goes through ``bingx_http_client``, so
every one connects over IPv4 with the explicit User-Agent. The application
builds only the read-only client until the execution adapter is registered
(BX.6.5); ``trade_client`` is the one entry point that can place orders.
``signed_transport`` serves the owner-run transfer script (bingx BX.4).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.bingx.http import bingx_http_client
from strategy_manager.shared.infrastructure.bingx.read_client import BingxReadOnlyClient
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials, BingxSigner
from strategy_manager.shared.infrastructure.bingx.trade_client import BingxTradeClient
from strategy_manager.shared.infrastructure.bingx.transport import BingxTransport
from strategy_manager.shared.infrastructure.clock import SystemClock


@asynccontextmanager
async def read_only_client(
    settings: Settings,
    credentials: BingxCredentials,
    clock: ClockPort | None = None,
) -> AsyncIterator[BingxReadOnlyClient]:
    """Yields a GET-only client bound to the supplied credentials."""
    signer = BingxSigner(credentials, clock or SystemClock())
    async with bingx_http_client(
        base_url=settings.bingx_base_url, timeout_seconds=settings.bingx_timeout_seconds
    ) as http:
        yield BingxReadOnlyClient(BingxTransport(http, signer))


@asynccontextmanager
async def trade_client(
    settings: Settings,
    credentials: BingxCredentials,
    clock: ClockPort | None = None,
) -> AsyncIterator[BingxTradeClient]:
    """Yields a client that can place orders, for the user's own vault key.

    A separate entry point from ``read_only_client``, as OKX's and Bybit's are: anything
    that only reads cannot reach a writing client by accident, and a call site asking for
    this one is stating plainly that it intends to move money.
    """
    signer = BingxSigner(credentials, clock or SystemClock())
    async with bingx_http_client(
        base_url=settings.bingx_base_url, timeout_seconds=settings.bingx_timeout_seconds
    ) as http:
        yield BingxTradeClient(BingxTransport(http, signer))


@asynccontextmanager
async def signed_transport(
    settings: Settings,
    credentials: BingxCredentials,
    clock: ClockPort | None = None,
) -> AsyncIterator[BingxTransport]:
    """Yields the signed transport itself, for the one owner-run script that writes
    (``scripts/transfer_bingx_funds.py``). Nothing in the application builds it."""
    signer = BingxSigner(credentials, clock or SystemClock())
    async with bingx_http_client(
        base_url=settings.bingx_base_url, timeout_seconds=settings.bingx_timeout_seconds
    ) as http:
        yield BingxTransport(http, signer)
