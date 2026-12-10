"""Request signing for the OKX V5 REST API.

Pure computation plus an injected clock: no HTTP, no persistence, no I/O.

OKX's contract, verified by probe OKX.1:

    sign over  timestamp + METHOD + requestPath (with its query) + body

HMAC-SHA256 with the API secret, BASE64 (not hex, unlike Bybit), sent as
``OK-ACCESS-SIGN`` beside ``OK-ACCESS-KEY``, ``OK-ACCESS-TIMESTAMP`` (ISO 8601 in
UTC with milliseconds, ``2026-12-10T12:00:00.715Z``) and ``OK-ACCESS-PASSPHRASE``,
the passphrase chosen when the key was created.

As with Bybit, the signed bytes are the sent bytes: ``SignedRequest`` carries
the exact path with its query and the exact body, so nothing rebuilds either.
"""

import base64
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from hashlib import sha256
from urllib.parse import urlencode

from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.errors import InvariantViolation

KEY_HEADER = "OK-ACCESS-KEY"
SIGNATURE_HEADER = "OK-ACCESS-SIGN"
TIMESTAMP_HEADER = "OK-ACCESS-TIMESTAMP"
PASSPHRASE_HEADER = "OK-ACCESS-PASSPHRASE"


@dataclass(frozen=True, slots=True, repr=False)
class OkxCredentials:
    """A key, its secret and its passphrase, held in memory only to sign."""

    api_key: str
    api_secret: str
    passphrase: str

    def __post_init__(self) -> None:
        for name in ("api_key", "api_secret", "passphrase"):
            if not getattr(self, name):
                raise InvariantViolation(f"OkxCredentials.{name} must not be empty")

    def __repr__(self) -> str:
        """A last-4 hint of the key at most (CLAUDE.md rule 8)."""
        return (
            f"OkxCredentials(api_key='***{self.api_key[-4:]}', api_secret='***', "
            "passphrase='***')"
        )


@dataclass(frozen=True, slots=True)
class SignedRequest:
    """Exactly what to put on the wire: send ``path_with_query`` and ``body`` as-is."""

    path_with_query: str
    headers: Mapping[str, str]
    body: str = ""


class OkxSigner:
    """Signs requests for the OKX V5 REST API."""

    def __init__(self, credentials: OkxCredentials, clock: ClockPort) -> None:
        self._credentials = credentials
        self._clock = clock

    def sign_get(self, path: str, params: Mapping[str, str] | None = None) -> SignedRequest:
        query = urlencode(dict(params or {}))
        path_with_query = f"{path}?{query}" if query else path
        return SignedRequest(
            path_with_query=path_with_query, headers=self._headers("GET", path_with_query, "")
        )

    def sign_post(self, path: str, body: str) -> SignedRequest:
        """``body`` is already serialized; it is signed and sent as that string."""
        return SignedRequest(
            path_with_query=path, headers=self._headers("POST", path, body), body=body
        )

    def _headers(self, method: str, path_with_query: str, body: str) -> Mapping[str, str]:
        """The timestamp is read once and used for the signature and the header."""
        timestamp = self._timestamp()
        digest = hmac.new(
            self._credentials.api_secret.encode("utf-8"),
            f"{timestamp}{method}{path_with_query}{body}".encode(),
            sha256,
        ).digest()
        return {
            KEY_HEADER: self._credentials.api_key,
            SIGNATURE_HEADER: base64.b64encode(digest).decode("ascii"),
            TIMESTAMP_HEADER: timestamp,
            PASSPHRASE_HEADER: self._credentials.passphrase,
        }

    def _timestamp(self) -> str:
        now = self._clock.now().astimezone(UTC)
        return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
