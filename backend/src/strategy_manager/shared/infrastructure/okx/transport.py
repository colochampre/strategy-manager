"""Signed HTTP transport for the OKX V5 REST API.

Signs, sends the exact signed bytes, unwraps ``{"code": "0", "msg": "",
"data": [...]}`` and turns every failure into ``OkxApiError``.

**The envelope is the contract.** A refusal comes back with a non-zero ``code``
over HTTP 200, and some (an unknown key, a wrong IP) over 401 with the same
envelope; both keep the code, because the code is what tells a refused key from
an unreachable venue. An answer that is not the envelope (Cloudflare's HTML
403, a non-JSON body) has no code. Every message is redacted before it is kept.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.redaction import redact
from strategy_manager.shared.infrastructure.okx.signer import OkxSigner

JSON_CONTENT_TYPE = "application/json"
SUCCESS_CODE = "0"


class OkxTransport:
    """Signs, sends and unwraps. Holds no opinion about any endpoint."""

    def __init__(self, http: httpx.AsyncClient, signer: OkxSigner) -> None:
        self._http = http
        self._signer = signer

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> list[Any]:
        signed = self._signer.sign_get(path, params)
        return await _send(
            "GET",
            path,
            lambda: self._http.get(signed.path_with_query, headers=dict(signed.headers)),
        )

    async def post(self, path: str, payload: Mapping[str, Any]) -> list[Any]:
        """``payload`` is serialized exactly once, here, before it is signed."""
        body = json.dumps(payload, separators=(",", ":"))
        signed = self._signer.sign_post(path, body)
        headers = {**signed.headers, "Content-Type": JSON_CONTENT_TYPE}
        return await _send(
            "POST",
            path,
            lambda: self._http.post(
                signed.path_with_query, headers=headers, content=signed.body.encode("utf-8")
            ),
        )


def _first_item_refusal(data: Any) -> tuple[str | None, str | None]:
    """The first row's ``sCode`` and ``sMsg`` when it names a failure.

    An order answered ``code 1`` carries its reason only here. ``sCode`` ``0``
    is a row that went through (a partial failure, ``code 2``), so it is skipped.
    """
    if not isinstance(data, list):
        return None, None
    for row in data:
        if isinstance(row, dict) and str(row.get("sCode") or "0") != SUCCESS_CODE:
            message = row.get("sMsg")
            return str(row["sCode"]), str(message) if message else None
    return None, None


async def _send(
    method: str, path: str, call: Callable[[], Awaitable[httpx.Response]]
) -> list[Any]:
    try:
        response = await call()
    except httpx.HTTPError as exc:
        # The exception's own text can name the host's address; only its type is kept.
        raise OkxApiError(f"{method} {path} failed: {type(exc).__name__}") from None

    status = None if response.status_code == httpx.codes.OK else response.status_code
    try:
        envelope = response.json()
    except ValueError:
        envelope = None

    if not isinstance(envelope, dict) or "code" not in envelope:
        detail = f"HTTP {status}" if status is not None else "a body that is not the envelope"
        raise OkxApiError(f"{method} {path} returned {detail}", http_status=status)

    code = str(envelope.get("code"))
    if code != SUCCESS_CODE or status is not None:
        item_code, item_message = _first_item_refusal(envelope.get("data"))
        message = redact(
            str(envelope.get("msg") or item_message or f"{method} {path} was refused by OKX")
        )
        detail = f"{code} {message}" if item_code is None else f"{code} {item_code} {message}"
        raise OkxApiError(
            detail,
            code=code,
            http_status=status,
            item_code=item_code,
            item_message=None if item_message is None else redact(item_message),
        )

    data = envelope.get("data")
    if not isinstance(data, list):
        raise OkxApiError(f"{method} {path} returned no data list")
    return data


class OkxPublicTransport:
    """The unsigned half: market data needs no key, so it takes none.

    Its constructor takes an HTTP client and nothing else, the property the
    pair catalogue's structural test relies on: a process that builds this has
    no way to sign. The envelope is unwrapped, and every failure becomes
    ``OkxApiError``, exactly as on the signed side.
    """

    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> list[Any]:
        return await _send(
            "GET", path, lambda: self._http.get(path, params=dict(params or {}))
        )
