"""Signed HTTP transport for the BingX REST API.

Signs, sends the exact signed query, unwraps ``{"code": 0, "msg": "", "data":
...}`` and turns every failure into ``BingxApiError``.

**The envelope is the contract.** A refusal usually comes back with a non-zero
``code`` over HTTP 200 (probe BX.1), and the code is what tells a refused key
from an unreachable venue, so it is kept whatever the status. An answer that is
not the envelope (an HTML page, a non-JSON body) has no code.

**One read is documented without the envelope**: the key's permissions answer
``{"permissions": [...], "ipAddresses": [...], ...}`` bare (probe BX.1).
``get_bare`` accepts that shape and only that call uses it; ``get`` refuses a
body without a ``code``. Both still read a failure envelope as a failure.

A write (``post``) is signed the same way, with the signed query in the URL and
no body.

``BingxPublicTransport`` is the keyless half: the same envelope rules over an
unsigned GET, for the catalogue and the price sources, which hold no key.

Every message is redacted before it is kept.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

import httpx

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.redaction import redact
from strategy_manager.shared.infrastructure.bingx.signer import BingxSigner

SUCCESS_CODE: Final = "0"


class BingxTransport:
    """Signs, sends and unwraps. Holds no opinion about any endpoint."""

    def __init__(self, http: httpx.AsyncClient, signer: BingxSigner) -> None:
        self._http = http
        self._signer = signer

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        """The envelope's ``data``, whatever its shape; the caller checks it."""
        return await _send("GET", path, self._call(path, params), bare=False)

    async def get_public(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        """An unsigned GET for market data (the catalogue, the mark price), which BX.5 read
        live without a key. Nothing about the account travels on it. Same envelope rules."""
        return await BingxPublicTransport(self._http).get(path, params)

    async def get_bare(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> Mapping[str, Any]:
        """A body documented without the envelope, returned as it came."""
        body = await _send("GET", path, self._call(path, params), bare=True)
        if not isinstance(body, dict):
            raise BingxApiError(f"GET {path} returned no object")
        return body

    async def post(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        """A signed write: the signed query in the URL and no body, as BingX's own examples
        and ccxt send it. Returns the envelope's ``data``; the caller checks it."""
        return await _send("POST", path, self._call(path, params, method="POST"), bare=False)

    async def delete(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        """A signed cancel, sent like a write: the signed query in the URL and no body."""
        return await _send("DELETE", path, self._call(path, params, method="DELETE"), bare=False)

    def _call(
        self, path: str, params: Mapping[str, str] | None, *, method: str = "GET"
    ) -> Callable[[], Awaitable[httpx.Response]]:
        signed = self._signer.sign(params)
        return lambda: self._http.request(
            method, f"{path}?{signed.query}", headers=dict(signed.headers)
        )


class BingxPublicTransport:
    """Unsigned reads of public market data (the catalogue, the mark price and its candles)
    for the API process and the price sources, which hold no key. Built without a signer,
    so it cannot sign: nothing about any account can travel on it. Same envelope rules."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        query = dict(params or {})
        return await _send("GET", path, lambda: self._http.get(path, params=query), bare=False)


async def _send(
    method: str, path: str, call: Callable[[], Awaitable[httpx.Response]], *, bare: bool
) -> Any:
    try:
        response = await call()
    except httpx.HTTPError as exc:
        # The exception's own text can name the host's address; only its type is kept.
        raise BingxApiError(f"{method} {path} failed: {type(exc).__name__}") from None

    status = None if response.status_code == httpx.codes.OK else response.status_code
    try:
        body = response.json()
    except ValueError:
        body = None

    if isinstance(body, dict) and "code" in body:
        code = str(body.get("code"))
        if code != SUCCESS_CODE or status is not None:
            message = redact(str(body.get("msg") or f"{method} {path} was refused by BingX"))
            raise BingxApiError(f"{code} {message}", code=code, http_status=status)
        return body.get("data")

    if bare and status is None and isinstance(body, dict):
        return body
    detail = f"HTTP {status}" if status is not None else "a body that is not the envelope"
    raise BingxApiError(f"{method} {path} returned {detail}", http_status=status)
