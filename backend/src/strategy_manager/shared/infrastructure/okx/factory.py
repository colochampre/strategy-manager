"""Builds configured OKX clients.

Credentials are passed in, never read here: the user's vault key, with its
passphrase, is the only source (CLAUDE.md rule 8). Every client goes through
``okx_http_client``, so every one connects over IPv4 with the explicit
User-Agent.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.read_client import OkxReadOnlyClient
from strategy_manager.shared.infrastructure.okx.signer import OkxCredentials, OkxSigner
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport


@asynccontextmanager
async def read_only_client(
    settings: Settings,
    credentials: OkxCredentials,
    clock: ClockPort | None = None,
) -> AsyncIterator[OkxReadOnlyClient]:
    """Yields a GET-only client bound to the supplied credentials."""
    signer = OkxSigner(credentials, clock or SystemClock())
    async with okx_http_client(
        base_url=settings.okx_base_url, timeout_seconds=settings.okx_timeout_seconds
    ) as http:
        yield OkxReadOnlyClient(OkxTransport(http, signer))
