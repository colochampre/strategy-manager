"""Asks OKX what a candidate key is allowed to do.

Two GETs, in this order:

1. ``GET /api/v5/account/balance?ccy=USDT`` -- rule 8a, the live read. A key the
   venue refuses fails here (``KeyRejected``) and nothing else is asked.
2. ``GET /api/v5/account/config`` -- ``perm``, the key's permissions as a comma
   list (``read_only,trade``; probe OKX.1), and ``uid``, the account the key
   belongs to (account uniqueness, as Bybit's ``userID``).

**Mapped onto the Bybit-shaped snapshot, fail-closed.** ``read_only`` is true
when ``trade`` is absent. Every token other than ``read_only`` and ``trade``
(``withdraw``, or one not known here) goes into ``wallet_permissions``, which
``evaluate_key`` refuses as a permission outside the transfer allowlist. A
missing or unusable ``perm`` leaves both ``None``: ``PERMISSIONS_UNAVAILABLE``.
One WARNING names the exchange and the field, never the payload, which carries
the key's bound IP and the account's uid.

The account and position modes in the same answer are not judged here: they
are read before each opening, as Bybit's margin mode is.

GET-only by construction: it builds an ``OkxReadOnlyClient``, which has no
method that writes.
"""

import logging
from collections.abc import Mapping
from typing import Any, Final

import httpx

from strategy_manager.accounts.domain.errors import KeyRejected, VenueUnreachable
from strategy_manager.accounts.domain.exchange_credential import ExchangeCredential
from strategy_manager.accounts.domain.key_policy import PermissionSnapshot
from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.okx import EXCHANGE
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.read_client import OkxReadOnlyClient
from strategy_manager.shared.infrastructure.okx.signer import OkxCredentials, OkxSigner
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport

logger = logging.getLogger(__name__)

_LIVE_READ_CURRENCY: Final = "USDT"
_READ: Final = "read_only"
_TRADE: Final = "trade"

# 50100 key frozen, 50101 key of another environment, 50105 wrong passphrase,
# 50111 invalid key, 50113 invalid signature, 50114 invalid authorization,
# 50119 key does not exist (also on the wrong regional host), 50110 IP not bound.
_UNMATCHED_IP: Final = "50110"
_AUTH_CODES: Final = frozenset(
    {"50100", "50101", "50105", "50111", "50113", "50114", "50119", _UNMATCHED_IP}
)


class OkxKeyInspector:
    """Implements ``KeyInspectorPort`` for OKX."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        clock: ClockPort,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._transport = transport

    @classmethod
    def from_settings(cls, settings: Settings, clock: ClockPort) -> "OkxKeyInspector":
        return cls(
            base_url=settings.okx_base_url,
            timeout_seconds=settings.okx_timeout_seconds,
            clock=clock,
        )

    async def inspect(self, credential: ExchangeCredential) -> PermissionSnapshot:
        if credential.api_passphrase is None:
            raise KeyRejected("okx: this key needs its passphrase")
        signer = OkxSigner(
            OkxCredentials(
                api_key=credential.api_key,
                api_secret=credential.api_secret,
                passphrase=credential.api_passphrase,
            ),
            self._clock,
        )
        async with okx_http_client(
            base_url=self.base_url,
            timeout_seconds=self._timeout_seconds,
            transport=self._transport,
        ) as http:
            client = OkxReadOnlyClient(OkxTransport(http, signer))
            try:
                await client.balances([_LIVE_READ_CURRENCY])
                config = await client.account_config()
            except OkxApiError as exc:
                raise _translate(exc) from None
        return _snapshot(config)


def _translate(exc: OkxApiError) -> KeyRejected | VenueUnreachable:
    if exc.code == _UNMATCHED_IP:
        return KeyRejected(
            f"okx rejected the key (code {_UNMATCHED_IP}): the source IP is not bound to this key"
        )
    if exc.code in _AUTH_CODES:
        return KeyRejected(f"okx rejected the key (code {exc.code})")
    if exc.code is not None:
        return VenueUnreachable(f"okx answered an unexpected code {exc.code}")
    if exc.http_status is not None:
        return VenueUnreachable(f"okx could not be read (HTTP {exc.http_status})")
    return VenueUnreachable("okx could not be read (transport failure or unexpected shape)")


def _snapshot(config: Mapping[str, Any]) -> PermissionSnapshot:
    tokens = _permission_tokens(config.get("perm"))
    if tokens is None:
        logger.warning(
            "%s account-config answer had no usable perm; the save will be refused as "
            "PERMISSIONS_UNAVAILABLE",
            EXCHANGE,
        )
    account_id = _account_id(config.get("uid"))
    if account_id is None:
        logger.warning(
            "%s account-config answer had no usable uid; the key is saved with its "
            "fingerprint only, so a different key of the same account is not caught",
            EXCHANGE,
        )
    if tokens is None:
        return PermissionSnapshot(account_id=account_id)
    return PermissionSnapshot(
        wallet_permissions=frozenset(tokens - {_READ, _TRADE}),
        read_only=_TRADE not in tokens,
        account_id=account_id,
    )


def _permission_tokens(value: object) -> frozenset[str] | None:
    if not isinstance(value, str):
        return None
    tokens = frozenset(token.strip() for token in value.split(",") if token.strip())
    return tokens or None


def _account_id(value: object) -> str | None:
    """OKX's ``uid`` is a string of digits on the wire. Anything else is not an id."""
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip()
    return None
