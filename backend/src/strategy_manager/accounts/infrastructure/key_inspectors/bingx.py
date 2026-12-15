"""Asks BingX what a candidate key is allowed to do.

Three GETs, in this order:

1. ``GET /openApi/swap/v3/user/balance`` -- rule 8a, the live read. A key the
   venue refuses fails here (``KeyRejected``) and nothing else is asked.
2. ``GET /openApi/v1/account/apiPermissions`` -- the key's permissions as
   integer codes (probe BX.1), answered without the envelope.
3. ``GET /openApi/account/v1/uid`` -- the account the key belongs to (account
   uniqueness, as Bybit's ``userID`` and OKX's ``uid``).

**Mapped onto the Bybit-shaped snapshot, fail-closed.** The codes, as BingX
documents them: 1 spot trade, 2 read, 3 perpetual trade, 4 universal transfer,
5 withdraw, 7 sub-account transfer.

- 1 and 2 are dropped: neither moves money off the platform.
- ``read_only`` is true when 3 is absent: 3 is what lets the key trade
  perpetuals, the only thing this system trades.
- 4 and 7 move money between the owner's own accounts and are named
  ``AccountTransfer`` and ``SubMemberTransfer``, the transfer allowlist Bybit's
  keys use, so ``evaluate_key`` accepts them and records the internal transfer.
- 5 is named ``Withdraw``, and a code not known here ``bingx permission code
  <n>``. Both land in ``wallet_permissions`` outside the allowlist, which
  ``evaluate_key`` refuses: an unknown permission is never read as harmless.

A missing or unusable ``permissions`` (not a non-empty list of integers) leaves
both ``None``: ``PERMISSIONS_UNAVAILABLE``. One WARNING names the exchange and
the field, never the payload, which carries the key and its IP list.

GET-only by construction: it builds a ``BingxReadOnlyClient``, which has no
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
from strategy_manager.shared.infrastructure.bingx import EXCHANGE
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.http import bingx_http_client
from strategy_manager.shared.infrastructure.bingx.read_client import BingxReadOnlyClient
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials, BingxSigner
from strategy_manager.shared.infrastructure.bingx.transport import BingxTransport

logger = logging.getLogger(__name__)

_SPOT_TRADE: Final = 1
_READ: Final = 2
_PERPETUAL_TRADE: Final = 3
_WALLET_NAMES: Final[Mapping[int, str]] = {
    4: "AccountTransfer",
    5: "Withdraw",
    7: "SubMemberTransfer",
}

# 100001 bad signature, 100004 permission denied, 100413 wrong key; 100419 the
# source IP is outside the key's IP list.
_UNLISTED_IP: Final = "100419"
_AUTH_CODES: Final = frozenset({"100001", "100004", "100413", _UNLISTED_IP})


class BingxKeyInspector:
    """Implements ``KeyInspectorPort`` for BingX."""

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
    def from_settings(cls, settings: Settings, clock: ClockPort) -> "BingxKeyInspector":
        return cls(
            base_url=settings.bingx_base_url,
            timeout_seconds=settings.bingx_timeout_seconds,
            clock=clock,
        )

    async def inspect(self, credential: ExchangeCredential) -> PermissionSnapshot:
        signer = BingxSigner(
            BingxCredentials(api_key=credential.api_key, api_secret=credential.api_secret),
            self._clock,
        )
        async with bingx_http_client(
            base_url=self.base_url,
            timeout_seconds=self._timeout_seconds,
            transport=self._transport,
        ) as http:
            client = BingxReadOnlyClient(BingxTransport(http, signer))
            try:
                await client.balances()
                permissions = await client.api_permissions()
                account = await client.account_uid()
            except BingxApiError as exc:
                raise _translate(exc) from None
        return _snapshot(permissions, account)


def _translate(exc: BingxApiError) -> KeyRejected | VenueUnreachable:
    if exc.code == _UNLISTED_IP:
        return KeyRejected(
            f"bingx rejected the key (code {_UNLISTED_IP}): the source IP is not in this "
            "key's IP list"
        )
    if exc.code in _AUTH_CODES:
        return KeyRejected(f"bingx rejected the key (code {exc.code})")
    if exc.code is not None:
        return VenueUnreachable(f"bingx answered an unexpected code {exc.code}")
    if exc.http_status is not None:
        return VenueUnreachable(f"bingx could not be read (HTTP {exc.http_status})")
    return VenueUnreachable("bingx could not be read (transport failure or unexpected shape)")


def _snapshot(permissions: Mapping[str, Any], account: Mapping[str, Any]) -> PermissionSnapshot:
    codes = _permission_codes(permissions.get("permissions"))
    if codes is None:
        logger.warning(
            "%s apiPermissions answer had no usable permissions; the save will be refused "
            "as PERMISSIONS_UNAVAILABLE",
            EXCHANGE,
        )
    account_id = _account_id(account.get("uid"))
    if account_id is None:
        logger.warning(
            "%s account answer had no usable uid; the key is saved with its fingerprint "
            "only, so a different key of the same account is not caught",
            EXCHANGE,
        )
    if codes is None:
        return PermissionSnapshot(account_id=account_id)
    return PermissionSnapshot(
        wallet_permissions=frozenset(
            _WALLET_NAMES.get(code, f"{EXCHANGE} permission code {code}")
            for code in codes - {_SPOT_TRADE, _READ, _PERPETUAL_TRADE}
        ),
        read_only=_PERPETUAL_TRADE not in codes,
        account_id=account_id,
    )


def _permission_codes(value: object) -> frozenset[int] | None:
    """A non-empty list of integers, or nothing usable. A bool is not a code."""
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(code, int) and not isinstance(code, bool) for code in value):
        return None
    return frozenset(value)


def _account_id(value: object) -> str | None:
    """BingX's ``uid`` is a positive integer; ASCII digits in a string are read too.

    ``str.isdigit`` alone also accepts other scripts' digits and superscripts,
    which ``int`` either parses into a different spelling or refuses with an
    error, so only ASCII digits count.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value) if value > 0 else None
    if isinstance(value, str):
        digits = value.strip()
        if digits.isascii() and digits.isdigit() and int(digits) > 0:
            return digits
    return None
