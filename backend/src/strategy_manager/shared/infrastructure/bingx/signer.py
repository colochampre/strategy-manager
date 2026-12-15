"""Request signing for the BingX REST API.

Pure computation plus an injected clock: no HTTP, no persistence, no I/O.

BingX's contract, verified by probe BX.1:

    every param plus ``timestamp`` (ms), sorted by key, joined raw as k=v&...

signed with HMAC-SHA256 under the API secret, as LOWERCASE hex (BingX's docs
prose says lowercase; their demo code upper-cases it), appended to the same
string as ``signature``. The key travels in ``X-BX-APIKEY``.

The signed string is the sent string: ``SignedRequest.query`` is what goes on
the wire, so nothing rebuilds or re-encodes it.
"""

import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Final

from strategy_manager.shared.application.ports import ClockPort
from strategy_manager.shared.domain.errors import InvariantViolation

KEY_HEADER: Final = "X-BX-APIKEY"
TIMESTAMP_PARAM: Final = "timestamp"
SIGNATURE_PARAM: Final = "signature"

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True, repr=False)
class BingxCredentials:
    """A key and its secret, held in memory only to sign."""

    api_key: str
    api_secret: str

    def __post_init__(self) -> None:
        for name in ("api_key", "api_secret"):
            if not getattr(self, name):
                raise InvariantViolation(f"BingxCredentials.{name} must not be empty")

    def __repr__(self) -> str:
        """A last-4 hint of the key at most (CLAUDE.md rule 8)."""
        return f"BingxCredentials(api_key='***{self.api_key[-4:]}', api_secret='***')"


@dataclass(frozen=True, slots=True)
class SignedRequest:
    """Exactly what to put on the wire: send ``query`` as-is, with ``headers``."""

    query: str
    headers: Mapping[str, str]


class BingxSigner:
    """Signs requests for the BingX REST API."""

    def __init__(self, credentials: BingxCredentials, clock: ClockPort) -> None:
        self._credentials = credentials
        self._clock = clock

    def sign(self, params: Mapping[str, str] | None = None) -> SignedRequest:
        fields = dict(params or {})
        for reserved in (TIMESTAMP_PARAM, SIGNATURE_PARAM):
            if reserved in fields:
                raise InvariantViolation(f"the signer sets {reserved!r}; a caller cannot")
        fields[TIMESTAMP_PARAM] = str(self._timestamp_ms())
        payload = "&".join(f"{name}={fields[name]}" for name in sorted(fields))
        signature = hmac.new(
            self._credentials.api_secret.encode("utf-8"), payload.encode("utf-8"), sha256
        ).hexdigest()
        return SignedRequest(
            query=f"{payload}&{SIGNATURE_PARAM}={signature}",
            headers={KEY_HEADER: self._credentials.api_key},
        )

    def _timestamp_ms(self) -> int:
        return (self._clock.now().astimezone(UTC) - _EPOCH) // timedelta(milliseconds=1)
