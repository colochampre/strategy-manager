"""OKX V5 REST adapter.

The third venue that can execute, beside Bybit and Binance. Structured as their
sibling: signer, transport, read client. Three things differ and each one fails
silently if forgotten (``openspec/changes/okx/tasks.md``, probe findings):

- every request names an explicit User-Agent, because Cloudflare in front of OKX
  refuses some default ones with an HTML 403;
- every connection leaves over IPv4, because a key bound to the VPS's IPv4
  address is refused when the request goes out over IPv6;
- error messages are redacted before they are kept, because OKX echoes the API
  key and the caller's IP in some of them.
"""

EXCHANGE = "okx"
