"""The one HTTP client configuration every BingX call uses.

- **IPv4 only.** The key is bound to the VPS's IPv4 address. Whether the VPS
  reaches BingX over IPv6 was not captured by probe BX.1, which forced IPv4, so
  it is not left to the resolver: binding the local side to ``0.0.0.0`` makes
  every connection leave over IPv4, as OKX's do.
- **An explicit User-Agent**, as on OKX, rather than relying on httpx's default.

``transport`` is for tests (``httpx.MockTransport``); production passes none and
gets the IPv4 one.
"""

from typing import Final

import httpx

USER_AGENT: Final = "strategy-manager/1.0"
IPV4_ONLY: Final = "0.0.0.0"


def bingx_http_client(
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
