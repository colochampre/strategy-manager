"""The one HTTP client configuration every OKX call uses.

- **IPv4 only.** The VPS reaches OKX over IPv6 by default, and a key bound to
  the VPS's IPv4 address is then refused with ``50110`` (probe OKX.1). Binding
  the local side to ``0.0.0.0`` makes every connection leave over IPv4, so the
  panel keeps naming one address to allow.
- **An explicit User-Agent.** Cloudflare in front of OKX refused Python's
  default ``urllib`` one with an HTML 403 (error 1010); httpx's default was not
  checked, and is not relied on.

``transport`` is for tests (``httpx.MockTransport``); production passes none and
gets the IPv4 one.
"""

from typing import Final

import httpx

USER_AGENT: Final = "strategy-manager/1.0"
IPV4_ONLY: Final = "0.0.0.0"


def okx_http_client(
    *,
    base_url: str,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout_seconds,
        headers={"User-Agent": USER_AGENT},
        transport=transport or httpx.AsyncHTTPTransport(local_address=IPV4_ONLY),
    )
