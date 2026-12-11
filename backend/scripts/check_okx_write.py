"""Manual check: the OKX writes the execution adapter will need, none of which opens a position.

This is NOT a test. It needs a real API credential (CLAUDE.md rule 1) and, with ``--confirm``,
it WRITES to a real account: it changes an instrument's leverage and puts it back, and it places
resting stop orders far from the price and cancels them. It never opens a position.

**It previews by default and only writes with ``--confirm``.** The preview sends GETs only.

**Why it exists (okx OKX.4).** The read probe (OKX.1) saw the account; nothing has written to
OKX yet. Before the execution adapter is specified (OKX.3b), these are seen on the real venue:

  - the leverage set on an isolated instrument in one-way mode, and read back
    (``POST /api/v5/account/set-leverage``, ``GET /api/v5/account/leverage-info``);
  - a resting stop (``POST /api/v5/trade/order-algo``, ``ordType: conditional``, a market stop on
    the mark price), sized in contracts and reduce-only, and the same with ``closeFraction: "1"``,
    the whole position: whether OKX takes either with no position open, how each rests, how it
    reads by its own client id, and how its cancel answers;
  - the answers for a client order id that does not exist, on the order and the algo lookups and
    cancels: the settle step must tell "never reached OKX" from "refused";
  - whether a UUID with its dashes (36 characters) is refused as a client order id: OKX documents
    up to 32 alphanumerics, so the adapter would send the UUID's 32 hex digits.

The account must be in futures mode (``acctLv`` 2) and one-way (``net_mode``), and hold no
position and no resting conditional order on the instrument, or nothing is written. The stops'
trigger sits ``--distance`` below the mark price (30% by default), and each is cancelled at once;
being reduce-only, one that fired with no position would close nothing. The leverage is put back
whatever happens after it changed, and a stop that cannot be cancelled ends the run in failure
with the words CANCEL BY HAND.

Prints the venue's answers with every id replaced by its length, and every message redacted (OKX
echoes the API key and the caller's IP in some): no secret, no id, no address.

Usage, on the VPS, as the service user:
    cd backend
    uv run python scripts/check_okx_write.py --user-email <e-mail>              # preview
    uv run python scripts/check_okx_write.py --user-email <e-mail> --confirm
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Mapping
from decimal import ROUND_DOWN, Decimal
from typing import Any, Final, NamedTuple, Protocol
from uuid import uuid4

import httpx
from probe_credentials import add_user_email_argument, vault_okx_credentials

from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.redaction import redact
from strategy_manager.shared.infrastructure.okx.signer import OkxSigner

DEFAULT_INST: Final = "SOL-USDT-SWAP"
DEFAULT_DISTANCE: Final = Decimal("0.30")
MIN_DISTANCE: Final = Decimal("0.10")
MAX_DISTANCE: Final = Decimal("0.50")
MAX_LEVERAGE: Final = 20
FUTURES_MODE: Final = "2"
ONE_WAY: Final = "net_mode"
OK: Final = "0"
NOTHING_WRITTEN: Final = "nothing was written"

# Field names that hold no id although they end like one.
NOT_IDS: Final = frozenset({"instId"})
MESSAGES: Final = frozenset({"msg", "sMsg"})


class Answer(NamedTuple):
    """One venue answer, kept whole: a refusal is a finding here, never an exception."""

    status: int
    code: str | None
    msg: str
    data: list[Any]


class RawOkx(Protocol):
    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Answer: ...

    async def post(self, path: str, payload: Any) -> Answer: ...


class HttpRawOkx:
    """Signs and sends like ``OkxTransport``, but hands back every answer instead of raising on
    a refusal, because the refusals are what this probe records."""

    def __init__(self, http: httpx.AsyncClient, signer: OkxSigner) -> None:
        self._http = http
        self._signer = signer

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Answer:
        signed = self._signer.sign_get(path, params)
        return await _answer(
            lambda: self._http.get(signed.path_with_query, headers=dict(signed.headers))
        )

    async def post(self, path: str, payload: Any) -> Answer:
        body = json.dumps(payload, separators=(",", ":"))
        signed = self._signer.sign_post(path, body)
        headers = {**signed.headers, "Content-Type": "application/json"}
        return await _answer(
            lambda: self._http.post(
                signed.path_with_query, headers=headers, content=body.encode("utf-8")
            )
        )


async def _answer(call: Callable[[], Any]) -> Answer:
    try:
        response = await call()
    except httpx.HTTPError as exc:
        # The exception's own text can name an address; only its type is kept.
        return Answer(status=0, code=None, msg=type(exc).__name__, data=[])
    try:
        envelope = response.json()
    except ValueError:
        envelope = None
    if not isinstance(envelope, dict) or "code" not in envelope:
        return Answer(
            status=response.status_code, code=None, msg="a body that is not the envelope", data=[]
        )
    data = envelope.get("data")
    return Answer(
        status=response.status_code,
        code=str(envelope.get("code")),
        msg=str(envelope.get("msg") or ""),
        data=data if isinstance(data, list) else [],
    )


# -- the pure parts -------------------------------------------------------------------------


def _is_id(key: str) -> bool:
    return key not in NOT_IDS and (
        key.endswith(("Id", "IdList")) or key.lower().endswith("uid")
    )


def _masked(value: Any) -> Any:
    if isinstance(value, list):
        return [_masked(item) for item in value]
    return f"<{len(str(value))} chars>"


def sanitize(payload: Any) -> Any:
    """The payload as it may be printed: each id replaced by its length, each message redacted."""
    if isinstance(payload, Mapping):
        shown: dict[str, Any] = {}
        for key, value in payload.items():
            if _is_id(str(key)) and isinstance(value, str | int | list):
                shown[key] = _masked(value)
            elif key in MESSAGES and isinstance(value, str):
                shown[key] = redact(value)
            else:
                shown[key] = sanitize(value)
        return shown
    if isinstance(payload, list):
        return [sanitize(item) for item in payload]
    return payload


def client_order_id() -> str:
    """A UUID4's 32 hex digits: OKX takes up to 32 alphanumerics, so not the dashed 36."""
    return uuid4().hex


def stop_trigger(mark: Decimal, distance: Decimal, tick: Decimal) -> Decimal:
    """The long's stop, ``distance`` below the mark, floored to the tick."""
    raw = mark * (1 - distance)
    return (raw / tick).to_integral_value(rounding=ROUND_DOWN) * tick


def probe_leverage(current: int, requested: int | None) -> int:
    """A leverage other than the one held, so the change is seen in the read back."""
    if requested is None:
        return 2 if current != 2 else 3
    if not 1 <= requested <= MAX_LEVERAGE:
        raise ValueError(f"--leverage must be 1 to {MAX_LEVERAGE}, got {requested}")
    if requested == current:
        raise ValueError(
            f"the instrument already holds {current}x; ask for another to see it change"
        )
    return requested


def account_refusal(config: Mapping[str, Any]) -> str | None:
    """Why this account cannot run the probe, or None. Its modes are read, never switched."""
    if str(config.get("acctLv")) != FUTURES_MODE:
        level = config.get("acctLv")
        return f"the account is in account mode {level}, not futures mode ({FUTURES_MODE})"
    if config.get("posMode") != ONE_WAY:
        return f"the account is in position mode {config.get('posMode')}, not {ONE_WAY}"
    return None


def accepted(answer: Answer) -> bool:
    return answer.code == OK and all(
        str(row.get("sCode", OK)) == OK for row in answer.data if isinstance(row, Mapping)
    )


async def what_is_held(okx: RawOkx, inst: str, *, after_writes: bool) -> list[str]:
    """What rests or is open on the instrument, and what could not be read: a refused read
    answers no rows, and reading those as "nothing" would write under a real position."""
    held: list[str] = []
    pending = await okx.get(
        "/api/v5/trade/orders-algo-pending", {"ordType": "conditional", "instId": inst}
    )
    if not accepted(pending):
        held.append(f"the conditional orders on {inst} could not be read (code {pending.code})")
    elif pending.data:
        how = "still" if after_writes else "already"
        held.append(f"{len(pending.data)} conditional order(s) {how} rest on {inst}")
    positions = await okx.get("/api/v5/account/positions", {"instType": "SWAP", "instId": inst})
    if not accepted(positions):
        held.append(f"the positions on {inst} could not be read (code {positions.code})")
    elif any(str(row.get("pos", "0")) not in ("0", "") for row in positions.data):
        held.append(f"a position is open on {inst}")
    return held


def first(answer: Answer) -> Mapping[str, Any]:
    row = answer.data[0] if answer.data else {}
    return row if isinstance(row, Mapping) else {}


# -- the run --------------------------------------------------------------------------------


async def run_probe(  # noqa: PLR0911, PLR0913, PLR0915 -- a linear script, one refusal per guard
    okx: RawOkx,
    *,
    inst: str,
    confirm: bool,
    leverage: int | None,
    distance: Decimal,
    say: Callable[[str], object] = print,
) -> int:
    def show(title: str, answer: Answer) -> None:
        say(f"\n== {title}: HTTP {answer.status} code={answer.code} msg={redact(answer.msg)!r}")
        say(json.dumps(sanitize(answer.data), indent=2, sort_keys=True))

    def refuse(reason: str) -> int:
        say(f"\nREFUSED: {reason}; {NOTHING_WRITTEN}.")
        return 1

    if not MIN_DISTANCE <= distance <= MAX_DISTANCE:
        return refuse(f"--distance must be {MIN_DISTANCE} to {MAX_DISTANCE}, got {distance}")
    if leverage is not None and not 1 <= leverage <= MAX_LEVERAGE:
        return refuse(f"--leverage must be 1 to {MAX_LEVERAGE}, got {leverage}")

    config = await okx.get("/api/v5/account/config")
    if not accepted(config):
        show("account/config", config)
        return refuse("the account configuration could not be read")
    modes = first(config)
    say(
        f"account: acctLv={modes.get('acctLv')} posMode={modes.get('posMode')}"
        f" perm={modes.get('perm')}"
    )
    reason = account_refusal(modes)
    if reason is not None:
        return refuse(reason)

    instrument = first(
        await okx.get("/api/v5/public/instruments", {"instType": "SWAP", "instId": inst})
    )
    mark_row = first(
        await okx.get("/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst})
    )
    if instrument.get("state") != "live" or not mark_row.get("markPx"):
        return refuse(f"{inst} is not a live perpetual with a mark price")
    min_size, tick = str(instrument["minSz"]), Decimal(str(instrument["tickSz"]))
    mark = Decimal(str(mark_row["markPx"]))
    trigger = stop_trigger(mark, distance, tick)
    say(
        f"{inst}: minSz={min_size} lotSz={instrument.get('lotSz')}"
        f" ctVal={instrument.get('ctVal')} tickSz={tick} mark={mark}"
    )
    say(f"the stops' trigger: {trigger} ({distance:%} below the mark)")

    held = await what_is_held(okx, inst, after_writes=False)
    if held:
        return refuse("; ".join(held))

    lever_info = await okx.get(
        "/api/v5/account/leverage-info", {"instId": inst, "mgnMode": "isolated"}
    )
    show("leverage-info, isolated, before", lever_info)
    original = str(first(lever_info).get("lever", ""))
    try:
        target = probe_leverage(int(Decimal(original)), leverage)
    except (ValueError, ArithmeticError) as exc:
        return refuse(str(exc) or "the held leverage could not be read")

    unknown = client_order_id()
    show(
        f"GET order, unknown clOrdId ({len(unknown)} chars)",
        await okx.get("/api/v5/trade/order", {"instId": inst, "clOrdId": unknown}),
    )
    dashed = str(uuid4())
    show(
        f"GET order, unknown clOrdId as a dashed UUID ({len(dashed)} chars)",
        await okx.get("/api/v5/trade/order", {"instId": inst, "clOrdId": dashed}),
    )
    show(
        "GET order-algo, unknown algoClOrdId",
        await okx.get("/api/v5/trade/order-algo", {"algoClOrdId": unknown}),
    )

    if not confirm:
        say(
            f"\nPREVIEW: would set {inst} isolated to {target}x and back to {original}x,"
            f" and place and cancel two stops at {trigger}; {NOTHING_WRITTEN}. Add --confirm."
        )
        return 0

    failures: list[str] = []
    try:
        show(
            f"set-leverage {target}x",
            await okx.post(
                "/api/v5/account/set-leverage",
                {"instId": inst, "lever": str(target), "mgnMode": "isolated"},
            ),
        )
        show(
            "leverage-info, isolated, after the set",
            await okx.get("/api/v5/account/leverage-info", {"instId": inst, "mgnMode": "isolated"}),
        )

        show(
            "cancel-order, unknown clOrdId",
            await okx.post("/api/v5/trade/cancel-order", {"instId": inst, "clOrdId": unknown}),
        )
        show(
            "cancel-algos, unknown algoClOrdId",
            await okx.post(
                "/api/v5/trade/cancel-algos", [{"instId": inst, "algoClOrdId": unknown}]
            ),
        )

        stop = {
            "instId": inst,
            "tdMode": "isolated",
            "side": "sell",
            "ordType": "conditional",
            "slTriggerPx": str(trigger),
            "slOrdPx": "-1",
            "slTriggerPxType": "mark",
        }
        for kind, size in (
            ("sized, reduce-only", {"sz": min_size, "reduceOnly": True}),
            ("closeFraction 1", {"closeFraction": "1"}),
        ):
            own = client_order_id()
            placed = await okx.post(
                "/api/v5/trade/order-algo", {**stop, **size, "algoClOrdId": own}
            )
            show(f"place stop, {kind}", placed)
            if not accepted(placed):
                continue
            show(
                f"pending conditional orders, {kind}",
                await okx.get(
                    "/api/v5/trade/orders-algo-pending", {"ordType": "conditional", "instId": inst}
                ),
            )
            show(
                f"GET order-algo by its algoClOrdId, {kind}",
                await okx.get("/api/v5/trade/order-algo", {"algoClOrdId": own}),
            )
            cancelled = await okx.post(
                "/api/v5/trade/cancel-algos", [{"instId": inst, "algoClOrdId": own}]
            )
            show(f"cancel stop, {kind}", cancelled)
            if not accepted(cancelled):
                failures.append(f"the {kind} stop was not cancelled")
            show(
                f"GET order-algo after the cancel, {kind}",
                await okx.get("/api/v5/trade/order-algo", {"algoClOrdId": own}),
            )
    finally:

        async def restore() -> None:
            show(
                f"set-leverage back to {original}x",
                await okx.post(
                    "/api/v5/account/set-leverage",
                    {"instId": inst, "lever": original, "mgnMode": "isolated"},
                ),
            )
            restored = await okx.get(
                "/api/v5/account/leverage-info", {"instId": inst, "mgnMode": "isolated"}
            )
            show("leverage-info, isolated, restored", restored)
            lever = first(restored).get("lever") if accepted(restored) else None
            if lever is None:
                failures.append("the restored leverage could not be read")
            elif str(lever) != original:
                failures.append(f"the leverage reads {lever}x, not the {original}x it held")

        async def nothing_held() -> None:
            failures.extend(await what_is_held(okx, inst, after_writes=True))

        # Each step runs even when the one before it raised: a failed restore must not hide
        # a stop left resting.
        for step, action in (
            ("restoring the leverage", restore),
            ("checking the instrument", nothing_held),
        ):
            try:
                await action()
            except Exception as exc:  # noqa: BLE001 -- recorded; the next step still runs
                failures.append(f"{step} raised {type(exc).__name__}")
        # Said here, so a run cut short by an error says it too before the error surfaces.
        for failure in failures:
            say(f"\nFAILED: {failure}.")
        if failures:
            say(
                f"CANCEL BY HAND in OKX's app: every conditional order on {inst};"
                " check its leverage and that no position is open."
            )

    if failures:
        return 1
    say("\nPROBE DONE")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_user_email_argument(parser)
    parser.add_argument(
        "--inst", default=DEFAULT_INST, help="the perpetual, OKX's spelling (SOL-USDT-SWAP)"
    )
    parser.add_argument(
        "--leverage",
        type=int,
        default=None,
        help="the leverage to set and read back (default: 2, or 3 if 2 is held)",
    )
    parser.add_argument(
        "--distance",
        type=Decimal,
        default=DEFAULT_DISTANCE,
        help="the stops' distance below the mark (0.10 to 0.50)",
    )
    parser.add_argument(
        "--confirm", action="store_true", help="write; without it, only GETs are sent"
    )
    args = parser.parse_args()

    settings = get_settings()
    async with vault_okx_credentials(settings, user_email=args.user_email) as credentials:
        print(f"Signing as ***{credentials.api_key[-4:]}  (from the vault)")
        signer = OkxSigner(credentials, SystemClock())
        async with okx_http_client(
            base_url=settings.okx_base_url, timeout_seconds=settings.okx_timeout_seconds
        ) as http:
            return await run_probe(
                HttpRawOkx(http, signer),
                inst=args.inst,
                confirm=args.confirm,
                leverage=args.leverage,
                distance=args.distance,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
