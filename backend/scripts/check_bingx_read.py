"""Read-only BingX probe (MV.1). Asks for the key at the terminal, stores nothing, sends only GETs.

The vault cannot hold a BingX key yet (`bingx` is no exchange of the schema), so this probe takes
the key from the terminal instead of loading it from the vault, as the first OKX probe did, and
prints which key it signs as. Standard library only, so it runs with the system python3 on the
VPS, from a terminal with a TTY:

    scp backend/scripts/check_bingx_read.py root@<vps>:/root/
    ssh -t root@<vps> "python3 /root/check_bingx_read.py; rm -f /root/check_bingx_read.py"

It prints no secret, no account id, no IP address and no order or trade id (ids are shown as their
length). Every venue message is redacted before it is printed.
"""

from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from typing import Any

HOST = "https://open-api.bingx.com"
SYMBOL = "SOL-USDT"
# The docs space the margin-type and position-mode reads at 2 a second; every signed call waits.
PAUSE_SECONDS = 0.6

PERMISSIONS = {
    1: "spot trade",
    2: "read",
    3: "perpetual trade",
    4: "universal transfer",
    5: "WITHDRAW",
    7: "sub-account transfer",
}

_REDACT = (
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<ipv4>"),
    (re.compile(r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b"), "<ipv6>"),
    # Account ids and order ids are long digit runs.
    (re.compile(r"\d{9,}"), "<digits>"),
)


def signed_query(secret: str, params: dict[str, str], *, timestamp_ms: int) -> str:
    """Every param and the timestamp, sorted by key, joined raw, then the lowercase hex HMAC-SHA256
    of that string appended as `signature`."""
    items = dict(params, timestamp=str(timestamp_ms))
    raw = "&".join(f"{name}={items[name]}" for name in sorted(items))
    signature = hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}&signature={signature}"


def redact(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<secret>")
    for pattern, mask in _REDACT:
        text = pattern.sub(mask, text)
    return text


def permission_names(codes: list[int]) -> list[str]:
    return [PERMISSIONS.get(code, f"unknown code {code}") for code in codes]


def _ipv4_only(original: Any) -> Any:
    def resolve(
        host: Any, port: Any, family: int = 0, socktype: int = 0, proto: int = 0, flags: int = 0
    ) -> Any:
        return original(host, port, socket.AF_INET, socktype, proto, flags)

    return resolve


def has_ipv6_address(host: str) -> bool:
    try:
        return bool(socket.getaddrinfo(host, 443, socket.AF_INET6))
    except OSError:
        return False


class Probe:
    def __init__(self, key: str, secret: str) -> None:
        self.key = key
        self.secret = secret

    def get(
        self, path: str, params: dict[str, str] | None = None, *, signed: bool = True
    ) -> tuple[str, str, Any]:
        params = params or {}
        if signed:
            query = signed_query(self.secret, params, timestamp_ms=int(time.time() * 1000))
            time.sleep(PAUSE_SECONDS)
        else:
            query = "&".join(f"{name}={value}" for name, value in params.items())
        headers = {"User-Agent": "strategy-manager-probe/1.0"}
        if signed:
            headers["X-BX-APIKEY"] = self.key
        url = HOST + path + (f"?{query}" if query else "")
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read().decode()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode(errors="replace")
            status = exc.code
        except (urllib.error.URLError, TimeoutError) as exc:
            return "NETWORK", type(exc).__name__, None
        try:
            body = json.loads(raw)
        except ValueError:
            text = " ".join(re.sub(r"<[^>]*>", " ", raw).split())[:200]
            return f"HTTP {status}", text, None
        if isinstance(body, dict) and "code" in body:
            return str(body.get("code")), str(body.get("msg", "")), body.get("data")
        # The key-permission read is documented without the envelope.
        return f"HTTP {status} (no envelope)", "", body

    def section(self, title: str, code: str, msg: str) -> bool:
        shown = f" msg={redact(msg, self.key, self.secret)}" if msg else ""
        print(f"\n== {title}: code={code}{shown}")
        return code == "0" or code.endswith("(no envelope)")


def show(row: dict[str, Any], names: tuple[str, ...]) -> None:
    for name in names:
        if name in row:
            print(f"  {name} = {row[name]!r}")


def id_length(value: Any) -> str:
    return f"<{len(str(value))} chars>" if value not in (None, "") else "<absent>"


def main() -> None:
    print("AAAA record for the API host:", has_ipv6_address("open-api.bingx.com"))
    # The key is bound to the VPS's IPv4 address; every call below leaves over IPv4.
    socket.getaddrinfo = _ipv4_only(socket.getaddrinfo)  # type: ignore[assignment]

    key = getpass.getpass("API key: ").strip()
    secret = getpass.getpass("Secret: ").strip()
    if not key or not secret:
        sys.exit("Both are required.")
    print("Signing as ***" + key[-4:])
    probe = Probe(key, secret)

    code, msg, data = probe.get("/openApi/swap/v2/server/time", signed=False)
    if probe.section("public clock", code, msg) and data:
        print("  skew_ms (venue - local):", int(data["serverTime"]) - int(time.time() * 1000))

    code, msg, data = probe.get("/openApi/v1/account/apiPermissions")
    if probe.section("key permissions", code, msg) and isinstance(data, dict):
        print("  fields:", sorted(data))
        print(
            "  permissions:",
            data.get("permissions"),
            "->",
            permission_names(data.get("permissions") or []),
        )
        print("  ip addresses bound:", len(data.get("ipAddresses") or []))
        print("  note present:", bool(data.get("note")))
    else:
        print("Stopping: the key does not authenticate.")
        return

    code, msg, data = probe.get("/openApi/account/v1/uid")
    if probe.section("account uid", code, msg) and isinstance(data, dict):
        print("  fields:", sorted(data))
        print("  uid:", id_length(data.get("uid")), "| accountStatus:", data.get("accountStatus"))

    code, msg, data = probe.get("/openApi/swap/v3/user/balance")
    if probe.section("perpetual balance v3", code, msg) and isinstance(data, list):
        for row in data:
            print("  fields:", sorted(row))
            show(
                row,
                (
                    "asset",
                    "balance",
                    "equity",
                    "unrealizedProfit",
                    "availableMargin",
                    "usedMargin",
                    "freezedMargin",
                ),
            )
            print(
                "  userId:",
                id_length(row.get("userId")),
                "| shortUid:",
                id_length(row.get("shortUid")),
            )

    code, msg, data = probe.get("/openApi/swap/v2/user/balance")
    if probe.section("perpetual balance v2", code, msg) and data is not None:
        balance = data.get("balance") if isinstance(data, dict) else data
        print("  shape:", type(balance).__name__)
        if isinstance(balance, dict):
            print("  fields:", sorted(balance))
            show(
                balance,
                ("asset", "balance", "equity", "availableMargin", "usedMargin", "freezedMargin"),
            )

    code, msg, data = probe.get("/openApi/swap/v2/quote/contracts", signed=False)
    if probe.section("perpetual catalogue", code, msg) and isinstance(data, list):
        print("  total:", len(data))
        print("  by currency:", dict(Counter(str(row.get("currency")) for row in data)))
        print("  by status:", dict(Counter(str(row.get("status")) for row in data)))
        plain = re.compile(r"^[A-Z0-9]+-USD[TC]$")
        odd = [str(row.get("symbol")) for row in data if not plain.match(str(row.get("symbol")))]
        print("  symbols not shaped COIN-USDT/USDC:", len(odd), odd[:5])
        print(
            "  api closed for opening:",
            sum(1 for row in data if str(row.get("apiStateOpen")) != "true"),
        )
        for wanted in (SYMBOL, "BTC-USDT", "STX-USDT"):
            row = next((row for row in data if row.get("symbol") == wanted), None)
            print(f"  -- {wanted}:", "absent" if row is None else "")
            if row is not None:
                show(
                    row,
                    (
                        "asset",
                        "currency",
                        "size",
                        "quantityPrecision",
                        "pricePrecision",
                        "tradeMinQuantity",
                        "tradeMinUSDT",
                        "takerFeeRate",
                        "status",
                        "apiStateOpen",
                        "apiStateClose",
                    ),
                )

    code, msg, data = probe.get(
        "/openApi/swap/v2/quote/premiumIndex", {"symbol": SYMBOL}, signed=False
    )
    if probe.section(f"mark price {SYMBOL}", code, msg) and isinstance(data, dict):
        show(data, ("symbol", "markPrice", "indexPrice", "updateTime"))

    code, msg, data = probe.get("/openApi/swap/v2/trade/leverage", {"symbol": SYMBOL})
    if probe.section(f"leverage {SYMBOL}", code, msg) and isinstance(data, dict):
        print("  fields:", sorted(data))
        show(data, ("longLeverage", "shortLeverage", "maxLongLeverage", "maxShortLeverage"))

    code, msg, data = probe.get("/openApi/swap/v2/trade/marginType", {"symbol": SYMBOL})
    if probe.section(f"margin type {SYMBOL}", code, msg) and isinstance(data, dict):
        print("  fields:", sorted(data))
        show(data, ("marginType", "symbol"))

    code, msg, data = probe.get("/openApi/swap/v1/positionSide/dual")
    if probe.section("position mode", code, msg) and isinstance(data, dict):
        show(data, ("dualSidePosition",))

    code, msg, data = probe.get("/openApi/swap/v2/user/positions")
    if probe.section("open positions", code, msg) and isinstance(data, list):
        print("  count:", len(data))
        for row in data[:5]:
            print("  fields:", sorted(row))
            show(
                row,
                (
                    "symbol",
                    "positionSide",
                    "positionAmt",
                    "availableAmt",
                    "isolated",
                    "leverage",
                    "avgPrice",
                    "markPrice",
                ),
            )

    code, msg, data = probe.get("/openApi/swap/v2/trade/openOrders")
    if probe.section("open orders", code, msg) and data is not None:
        orders = data.get("orders", []) if isinstance(data, dict) else data
        print("  count:", len(orders))
        print("  types:", dict(Counter(str(order.get("type")) for order in orders)))

    code, msg, data = probe.get("/openApi/swap/v2/user/commissionRate")
    if probe.section("fee rate", code, msg) and isinstance(data, dict):
        show(data.get("commission") or data, ("takerCommissionRate", "makerCommissionRate"))

    unknown = uuid.uuid4().hex
    code, msg, data = probe.get(
        "/openApi/swap/v2/trade/order", {"symbol": SYMBOL, "clientOrderId": unknown}
    )
    probe.section("order lookup by an unknown client order id", code, msg)
    if data:
        print("  data shape:", type(data).__name__, sorted(data) if isinstance(data, dict) else "")

    now_ms = int(time.time() * 1000)
    window = {
        "symbol": SYMBOL,
        "startTs": str(now_ms - 7 * 86_400_000 + 60_000),
        "endTs": str(now_ms),
        "pageIndex": "1",
        "pageSize": "50",
    }
    code, msg, data = probe.get("/openApi/swap/v2/trade/fillHistory", window)
    if probe.section(f"fill history {SYMBOL}, last 7 days", code, msg) and isinstance(data, dict):
        fills = data.get("fill_history_orders") or []
        print(
            "  data fields:", sorted(data), "| total:", data.get("total"), "| returned:", len(fills)
        )
        for fill in fills[:5]:
            print("  fields:", sorted(fill))
            show(
                fill,
                (
                    "symbol",
                    "side",
                    "positionSide",
                    "role",
                    "qty",
                    "price",
                    "commission",
                    "commissionAsset",
                    "filledTime",
                    "realisedPNL",
                ),
            )
            print(
                "  orderId:",
                id_length(fill.get("orderId")),
                "| tradeId:",
                id_length(fill.get("tradeId")),
                "| clientOrderID:",
                id_length(fill.get("clientOrderID")),
            )

    print("\nPROBE DONE")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Interrupted.")
