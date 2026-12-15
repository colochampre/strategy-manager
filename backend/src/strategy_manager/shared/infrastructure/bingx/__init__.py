"""BingX REST adapter (USDT-margined perpetuals).

The fourth venue beside Bybit, Binance and OKX, structured as their sibling:
signer, transport, read client. What probe BX.1 found that each fails silently
if forgotten (``openspec/changes/bingx/tasks.md``, probe findings):

- the key is bound to the VPS's IPv4 address, so every connection leaves over
  IPv4, as OKX's do;
- every request names an explicit User-Agent;
- business errors come back over HTTP 200 with a non-zero ``code``, so the code
  is read, never the status alone;
- the key-permission read answers WITHOUT the ``{code, msg, data}`` envelope,
  and only the call made for it accepts that shape;
- messages are redacted before they are kept: a venue message can carry the
  caller's IP, the key or the account's id.
"""

EXCHANGE = "bingx"
