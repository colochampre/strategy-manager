"""Read-only OKX probe. Asks for the key at the terminal, stores nothing, sends only GETs.

The vault cannot hold an OKX key yet (no passphrase, no exchange), so this probe takes the key
from the terminal instead of loading it from the vault, and prints which key it signs as.
Standard library only, so it runs with the system python3 on the VPS, from a TTY:

    ssh -t root@<vps> "python3 /root/check_okx_read.py; rm -f /root/check_okx_read.py"

Prints no secret, no account id and no IP address.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# my.okx.com and app.okx.com answer 50119 "API key doesn't exist" for this account's key.
HOSTS = ("https://www.okx.com",)
HOST = HOSTS[0]
INST = "SOL-USDT-SWAP"

# The VPS reaches OKX over IPv6 by default (50110, IP not in the whitelist), and the key is bound
# to the IPv4 address only.
_getaddrinfo = socket.getaddrinfo


def _ipv4_only(host, port, family=0, socktype=0, proto=0, flags=0):
    return _getaddrinfo(host, port, socket.AF_INET, socktype, proto, flags)


socket.getaddrinfo = _ipv4_only

# OKX echoes the API key and the caller's IP inside some error messages.
_REDACT = (
    (re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"), "<key>"),
    (re.compile(r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b"), "<ipv6>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<ipv4>"),
)


def redact(text: str) -> str:
    for pattern, mask in _REDACT:
        text = pattern.sub(mask, text)
    return text


CONFIG_FIELDS = (
    "acctLv", "posMode", "perm", "autoLoan", "ctIsoMode", "mgnIsoMode", "level", "levelTmp",
    "greeksType", "roleType", "type", "kycLv", "acctStpMode", "enableSpotBorrow", "liquidationGear",
    "feeType", "settleCcy",
)


def ask() -> tuple[str, str, str]:
    key = getpass.getpass("API key: ").strip()
    secret = getpass.getpass("Secret: ").strip()
    phrase = getpass.getpass("Passphrase: ").strip()
    if not key or not secret or not phrase:
        sys.exit("All three are required.")
    return key, secret, phrase


def get(creds: tuple[str, str, str] | None, path: str, params: dict[str, str] | None = None):
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    request_path = path + query
    # Cloudflare in front of OKX answers 403 / error 1010 to urllib's default User-Agent.
    headers = {"Content-Type": "application/json", "User-Agent": "strategy-manager-probe/1.0"}
    if creds is not None:
        key, secret, phrase = creds
        # timezone.utc, not datetime.UTC: the VPS's system python3 may predate 3.11.
        now = datetime.now(timezone.utc)  # noqa: UP017
        ts = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        mac = hmac.new(secret.encode(), (ts + "GET" + request_path).encode(), hashlib.sha256)
        headers.update({
            "OK-ACCESS-KEY": key,
            "OK-ACCESS-SIGN": base64.b64encode(mac.digest()).decode(),
            "OK-ACCESS-TIMESTAMP": ts,
            "OK-ACCESS-PASSPHRASE": phrase,
        })
    req = urllib.request.Request(HOST + request_path, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            body = json.loads(raw)
        except ValueError:
            text = " ".join(re.sub(r"<[^>]*>", " ", raw).split())[:200]
            server = exc.headers.get("Server", "?")
            return f"HTTP {exc.code}", f"[server={server}] {text}", []
    except (urllib.error.URLError, TimeoutError) as exc:
        return "NETWORK", type(exc).__name__, []
    return str(body.get("code")), str(body.get("msg", "")), body.get("data") or []


def section(title: str, code: str, msg: str) -> bool:
    print(f"\n== {title}: code={code}" + (f" msg={redact(msg)}" if msg else ""))
    return code == "0"


def main() -> None:
    global HOST
    creds = ask()
    print("Signing as ***" + creds[0][-4:])

    chosen = None
    for host in HOSTS:
        HOST = host
        code, msg, data = get(None, "/api/v5/public/time")
        if section(f"{host} public clock", code, msg) and data:
            print("   skew_ms (venue - local):", int(data[0]["ts"]) - int(time.time() * 1000))
        code, msg, data = get(creds, "/api/v5/account/config")
        if section(f"{host} signed account/config", code, msg) and data and chosen is None:
            chosen = (host, data)
    if chosen is None:
        print("\nStopping: the key authenticates on no host.")
        return
    HOST, data = chosen
    print(f"\nUsing {HOST}")

    if data:
        cfg = data[0]
        print("fields:", sorted(cfg))
        for name in CONFIG_FIELDS:
            if name in cfg:
                print(f"  {name} = {cfg[name]!r}")
        uid = str(cfg.get("uid", ""))
        main_account = uid == str(cfg.get("mainUid", ""))
        print("  uid present:", bool(uid), "| digits:", len(uid), "| equals mainUid:", main_account)
    else:
        print("Stopping: the key does not authenticate.")
        return

    code, msg, data = get(creds, "/api/v5/account/balance", {"ccy": "USDT"})
    if section("trading account balance USDT", code, msg) and data:
        top = data[0]
        print("top fields:", sorted(top))
        for name in ("totalEq", "adjEq", "isoEq"):
            print(f"  {name} = {top.get(name)!r}")
        for detail in top.get("details", []):
            for name in sorted(detail):
                print(f"  details.{name} = {detail[name]!r}")

    code, msg, data = get(creds, "/api/v5/asset/balances", {"ccy": "USDT"})
    if section("funding account balance USDT", code, msg):
        for row in data:
            print("  ", {k: row.get(k) for k in ("ccy", "bal", "availBal", "frozenBal")})
        if not data:
            print("   (no USDT in funding)")

    for mode in ("isolated", "cross"):
        params = {"instId": INST, "mgnMode": mode}
        code, msg, data = get(creds, "/api/v5/account/leverage-info", params)
        if section(f"leverage-info {INST} {mode}", code, msg):
            for row in data:
                print("  ", {k: row.get(k) for k in ("instId", "mgnMode", "posSide", "lever")})

    params = {"instId": INST, "tdMode": "isolated"}
    code, msg, data = get(creds, "/api/v5/account/max-avail-size", params)
    if section(f"max-avail-size {INST} isolated", code, msg):
        for row in data:
            print("  ", {k: row.get(k) for k in ("availBuy", "availSell")})

    code, msg, data = get(creds, "/api/v5/account/positions", {"instType": "SWAP"})
    if section("open SWAP positions", code, msg):
        print("   count:", len(data))
        if data:
            print("   fields:", sorted(data[0]))

    code, msg, data = get(creds, "/api/v5/trade/orders-algo-pending", {"ordType": "conditional"})
    if section("pending conditional algo orders", code, msg):
        print("   count:", len(data))

    params = {"instType": "SWAP", "instFamily": "SOL-USDT"}
    code, msg, data = get(creds, "/api/v5/account/trade-fee", params)
    if section("SWAP trade fee", code, msg):
        for row in data:
            print("  ", {k: row.get(k) for k in ("level", "taker", "maker", "takerU", "makerU")})

    print("\nPROBE DONE")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Interrupted.")
