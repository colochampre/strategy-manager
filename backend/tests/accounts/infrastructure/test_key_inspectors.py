"""The venue key inspectors -- rule 8a's live read plus the facts a venue can prove.

Every request goes through ``httpx.MockTransport``, which records each method
and path, so "GET-only, never an order, never SAPI" is a checked fact and not a
comment. Rule 1: no real credential; the keys below are made up.

Payload shapes come from what ``scripts/check_key_permissions.py`` documents
and the probes recorded (tasks.md, "PR 1 -- Probe results" and probe P6), never
from a real payload.
"""

import ast
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from strategy_manager.accounts.domain.errors import KeyRejected, VenueUnreachable
from strategy_manager.accounts.domain.exchange_credential import ExchangeCredential
from strategy_manager.accounts.domain.key_policy import PermissionSnapshot, UnservedExchange
from strategy_manager.accounts.infrastructure.key_inspectors import binance as binance_module
from strategy_manager.accounts.infrastructure.key_inspectors import bingx as bingx_module
from strategy_manager.accounts.infrastructure.key_inspectors import bybit as bybit_module
from strategy_manager.accounts.infrastructure.key_inspectors import okx as okx_module
from strategy_manager.accounts.infrastructure.key_inspectors.binance import BinanceKeyInspector
from strategy_manager.accounts.infrastructure.key_inspectors.bingx import BingxKeyInspector
from strategy_manager.accounts.infrastructure.key_inspectors.bybit import BybitKeyInspector
from strategy_manager.accounts.infrastructure.key_inspectors.okx import OkxKeyInspector
from strategy_manager.accounts.infrastructure.key_inspectors.registry import KeyInspectorRegistry
from strategy_manager.shared.config import Settings

API_KEY = "FAKE-INSPECTOR-KEY-abcd"
API_SECRET = "FAKE-INSPECTOR-SECRET-wxyz"
WHITELISTED_IP = "203.0.113.7"


class FrozenClock:
    def now(self) -> datetime:
        return datetime(2026, 9, 29, 12, 0, 0, tzinfo=UTC)


class Recorder:
    """A MockTransport handler that remembers every request it saw."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response]) -> None:
        self._answer = answer
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._answer(request)

    @property
    def methods(self) -> list[str]:
        return [request.method for request in self.requests]

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def _credential(exchange: str) -> ExchangeCredential:
    return ExchangeCredential(
        exchange=exchange, label="default", api_key=API_KEY, api_secret=API_SECRET
    )


# --- Bybit -----------------------------------------------------------------

# P4: wallet-balance UNIFIED, reduced to the envelope the read client unwraps.
BYBIT_WALLET_BALANCE: dict[str, Any] = {
    "retCode": 0,
    "retMsg": "OK",
    "result": {"list": [{"accountType": "UNIFIED", "coin": []}]},
}


BYBIT_USER_ID = 900000001
"""A made-up Bybit ``userID``, an integer on the wire as Bybit sends it."""


def _bybit_key_info(
    *,
    read_only: object = 0,
    wallet: object = ("AccountTransfer", "SubMemberTransfer"),
    user_id: object = BYBIT_USER_ID,
) -> dict[str, Any]:
    """P1/P2 shape. The lists other than ``Wallet`` are present on purpose: a
    read-only key still lists ``ContractTrade`` and ``Derivatives``."""
    permissions: dict[str, Any] = {
        "ContractTrade": ["Order", "Position"],
        "Derivatives": ["DerivativesTrade"],
    }
    if wallet is not None:
        permissions["Wallet"] = list(wallet) if isinstance(wallet, tuple) else wallet
    result: dict[str, Any] = {
        "id": "1",
        "apiKey": API_KEY,
        "permissions": permissions,
        "ips": [WHITELISTED_IP],
        "expiredAt": "1970-01-01T00:00:00Z",
        "deadlineDay": -2,
    }
    if read_only is not None:
        result["readOnly"] = read_only
    if user_id is not None:
        result["userID"] = user_id
    return {"retCode": 0, "retMsg": "OK", "result": result}


def _bybit_answer(
    key_info: dict[str, Any] | None = None, balance: dict[str, Any] | None = None
) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v5/account/wallet-balance":
            return httpx.Response(200, json=balance or BYBIT_WALLET_BALANCE)
        if request.url.path == "/v5/user/query-api":
            return httpx.Response(200, json=key_info or _bybit_key_info())
        return httpx.Response(404, json={"retCode": 404, "retMsg": "unexpected path"})

    return answer


def _bybit(recorder: Recorder) -> BybitKeyInspector:
    return BybitKeyInspector(
        base_url="https://bybit.test",
        timeout_seconds=5.0,
        recv_window_ms=5000,
        clock=FrozenClock(),
        transport=httpx.MockTransport(recorder),
    )


async def test_bybit_inspector_calls_wallet_balance_and_query_api_never_an_order() -> None:
    recorder = Recorder(_bybit_answer())

    snapshot = await _bybit(recorder).inspect(_credential("bybit"))

    assert recorder.paths == ["/v5/account/wallet-balance", "/v5/user/query-api"]
    assert recorder.methods == ["GET", "GET"]
    assert recorder.requests[0].url.params["accountType"] == "UNIFIED"
    assert snapshot == PermissionSnapshot(
        wallet_permissions=frozenset({"AccountTransfer", "SubMemberTransfer"}),
        read_only=False,
        account_id=str(BYBIT_USER_ID),
    )


async def test_bybit_inspector_read_only_one_maps_to_true_regardless_of_the_permission_lists() -> (
    None
):
    recorder = Recorder(_bybit_answer(_bybit_key_info(read_only=1)))

    snapshot = await _bybit(recorder).inspect(_credential("bybit"))

    assert snapshot.read_only is True


@pytest.mark.parametrize(
    "wallet", [None, "Withdraw", {"AccountTransfer": True}, ["AccountTransfer", 7]]
)
async def test_bybit_inspector_missing_or_non_list_wallet_is_none_and_warns_once_naming_the_exchange(  # noqa: E501
    wallet: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_bybit_answer(_bybit_key_info(wallet=wallet)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _bybit(recorder).inspect(_credential("bybit"))

    assert snapshot.wallet_permissions is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "bybit" in message
    for leaked in (API_KEY, API_SECRET, WHITELISTED_IP, "AccountTransfer"):
        assert leaked not in message


@pytest.mark.parametrize("read_only", [None, "0", 2, True, "true"])
async def test_bybit_inspector_missing_or_unrecognised_read_only_is_none_and_warns_once(
    read_only: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_bybit_answer(_bybit_key_info(read_only=read_only)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _bybit(recorder).inspect(_credential("bybit"))

    assert snapshot.read_only is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "bybit" in warnings[0].getMessage()
    assert WHITELISTED_IP not in warnings[0].getMessage()


async def test_bybit_inspector_a_complete_answer_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = Recorder(_bybit_answer())

    with caplog.at_level(logging.WARNING):
        await _bybit(recorder).inspect(_credential("bybit"))

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


@pytest.mark.parametrize("user_id", [900000001, "900000001"])
async def test_bybit_inspector_reads_the_account_id_from_the_payload_it_already_fetched(
    user_id: object,
) -> None:
    recorder = Recorder(_bybit_answer(_bybit_key_info(user_id=user_id)))

    snapshot = await _bybit(recorder).inspect(_credential("bybit"))

    assert snapshot.account_id == "900000001"
    assert recorder.paths == ["/v5/account/wallet-balance", "/v5/user/query-api"]


@pytest.mark.parametrize("user_id", [None, "", "   ", 0, True, 1.5, ["900000001"]])
async def test_bybit_inspector_a_payload_without_a_usable_user_id_gives_none_and_warns_once(
    user_id: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_bybit_answer(_bybit_key_info(user_id=user_id)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _bybit(recorder).inspect(_credential("bybit"))

    assert snapshot.account_id is None
    # The rest of the answer is still read: only the account id is missing.
    assert snapshot.read_only is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "bybit" in message
    for leaked in (API_KEY, API_SECRET, WHITELISTED_IP, "900000001"):
        assert leaked not in message


async def test_bybit_inspector_never_logs_the_account_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = Recorder(_bybit_answer(_bybit_key_info(read_only="x")))

    with caplog.at_level(logging.DEBUG):
        await _bybit(recorder).inspect(_credential("bybit"))

    assert str(BYBIT_USER_ID) not in caplog.text


@pytest.mark.parametrize("code", [10003, 10004, 33004])
@pytest.mark.parametrize("failing_path", ["/v5/account/wallet-balance", "/v5/user/query-api"])
async def test_bybit_inspector_maps_auth_codes_to_key_rejected_on_either_call(
    code: int, failing_path: str
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == failing_path:
            return httpx.Response(200, json={"retCode": code, "retMsg": "nope", "result": {}})
        return _bybit_answer()(request)

    recorder = Recorder(answer)

    with pytest.raises(KeyRejected) as raised:
        await _bybit(recorder).inspect(_credential("bybit"))

    assert str(code) in str(raised.value)
    assert API_KEY not in str(raised.value)
    assert API_SECRET not in str(raised.value)


async def test_bybit_inspector_maps_10010_to_key_rejected_naming_the_ip_binding() -> None:
    """An IP mismatch is the likeliest mistake when saving a new key. As
    "unreachable" it would invite a retry that can never succeed."""
    body = {"retCode": 10010, "retMsg": f"Unmatched IP {WHITELISTED_IP}", "result": {}}
    recorder = Recorder(lambda _r: httpx.Response(200, json=body))

    with pytest.raises(KeyRejected) as raised:
        await _bybit(recorder).inspect(_credential("bybit"))

    assert str(raised.value) == (
        "bybit rejected the key (retCode 10010): the source IP is not bound to this key"
    )
    assert WHITELISTED_IP not in str(raised.value)


async def test_bybit_inspector_maps_5xx_and_transport_failures_to_venue_unreachable() -> None:
    down = Recorder(lambda _r: httpx.Response(503, text="upstream down"))
    with pytest.raises(VenueUnreachable):
        await _bybit(down).inspect(_credential("bybit"))

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(VenueUnreachable):
        await _bybit(Recorder(refuse)).inspect(_credential("bybit"))


# --- Binance ---------------------------------------------------------------

# Probe P6's `/fapi/v2/account` payload: the ACCOUNT-level flags were True on a
# key that could neither trade futures nor withdraw. Fed to the inspector to
# prove it does not read them.
P6_V2_ACCOUNT: dict[str, Any] = {
    "canTrade": True,
    "canDeposit": True,
    "canWithdraw": True,
    "feeTier": 0,
    "totalWalletBalance": "0.00000000",
    "assets": [],
    "positions": [],
}


def _binance(recorder: Recorder) -> BinanceKeyInspector:
    return BinanceKeyInspector(
        base_url="https://fapi.test",
        timeout_seconds=5.0,
        recv_window_ms=5000,
        clock=FrozenClock(),
        transport=httpx.MockTransport(recorder),
    )


async def test_binance_inspector_calls_fapi_v3_account_only_never_sapi_never_an_order() -> None:
    recorder = Recorder(lambda _r: httpx.Response(200, json={"assets": []}))

    snapshot = await _binance(recorder).inspect(_credential("binance"))

    assert recorder.paths == ["/fapi/v3/account"]
    assert recorder.methods == ["GET"]
    assert snapshot == PermissionSnapshot()


async def test_binance_inspector_ignores_can_trade_and_can_withdraw_p6_fixture_snapshot_stays_empty() -> (  # noqa: E501
    None
):
    recorder = Recorder(lambda _r: httpx.Response(200, json=P6_V2_ACCOUNT))

    snapshot = await _binance(recorder).inspect(_credential("binance"))

    assert snapshot.wallet_permissions is None
    assert snapshot.read_only is None
    assert snapshot == PermissionSnapshot()


@pytest.mark.parametrize("code", [-2014, -2015, -1022])
async def test_binance_inspector_maps_2014_2015_1022_to_key_rejected(code: int) -> None:
    body = {"code": code, "msg": "Invalid API-key, IP, or permissions for action."}
    recorder = Recorder(lambda _r: httpx.Response(401, json=body))

    with pytest.raises(KeyRejected) as raised:
        await _binance(recorder).inspect(_credential("binance"))

    assert str(code) in str(raised.value)
    assert API_KEY not in str(raised.value)


async def test_binance_inspector_2015_detail_says_it_also_covers_a_wrong_ip_or_permission() -> None:
    body = {"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."}
    recorder = Recorder(lambda _r: httpx.Response(401, json=body))

    with pytest.raises(KeyRejected) as raised:
        await _binance(recorder).inspect(_credential("binance"))

    message = str(raised.value).lower()
    assert "ip" in message
    assert "permission" in message


async def test_binance_inspector_maps_5xx_451_and_transport_failures_to_venue_unreachable() -> None:
    for status in (500, 503, 451):
        recorder = Recorder(lambda _r, s=status: httpx.Response(s, text="upstream"))
        with pytest.raises(VenueUnreachable):
            await _binance(recorder).inspect(_credential("binance"))

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(VenueUnreachable):
        await _binance(Recorder(refuse)).inspect(_credential("binance"))


async def test_binance_inspector_a_non_object_body_is_venue_unreachable_not_a_pass() -> None:
    recorder = Recorder(lambda _r: httpx.Response(200, content=json.dumps([1, 2, 3])))

    with pytest.raises(VenueUnreachable):
        await _binance(recorder).inspect(_credential("binance"))


# --- OKX -------------------------------------------------------------------

OKX_API_KEY = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
OKX_PASSPHRASE = "FAKE-INSPECTOR-PASSPHRASE"
OKX_UID = "100000000000000001"
"""A made-up 18-digit OKX ``uid``, a string on the wire as OKX sends it."""


def _okx_credential(passphrase: str | None = OKX_PASSPHRASE) -> ExchangeCredential:
    return ExchangeCredential(
        exchange="okx",
        label="default",
        api_key=OKX_API_KEY,
        api_secret=API_SECRET,
        api_passphrase=passphrase,
    )


def _okx_config(*, perm: object = "read_only,trade", uid: object = OKX_UID) -> dict[str, Any]:
    """Probe OKX.1's ``account/config`` shape, reduced to the fields read plus
    two that are present and not read."""
    entry: dict[str, Any] = {"acctLv": "2", "posMode": "net_mode", "ip": WHITELISTED_IP}
    if perm is not None:
        entry["perm"] = perm
    if uid is not None:
        entry["uid"] = uid
    return {"code": "0", "msg": "", "data": [entry]}


OKX_BALANCE: dict[str, Any] = {
    "code": "0",
    "msg": "",
    "data": [{"details": [{"ccy": "USDT", "cashBal": "5.664", "availBal": "5.664"}]}],
}


def _okx_answer(
    config: dict[str, Any] | None = None, balance: dict[str, Any] | None = None
) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v5/account/balance":
            return httpx.Response(200, json=balance or OKX_BALANCE)
        if request.url.path == "/api/v5/account/config":
            return httpx.Response(200, json=config or _okx_config())
        return httpx.Response(404, json={"code": "404", "msg": "unexpected path"})

    return answer


def _okx(recorder: Recorder) -> OkxKeyInspector:
    return OkxKeyInspector(
        base_url="https://okx.test",
        timeout_seconds=5,
        clock=FrozenClock(),
        transport=httpx.MockTransport(recorder),
    )


async def test_okx_inspector_reads_the_balance_then_the_config_never_an_order() -> None:
    recorder = Recorder(_okx_answer())

    snapshot = await _okx(recorder).inspect(_okx_credential())

    assert recorder.methods == ["GET", "GET"]
    assert recorder.paths == ["/api/v5/account/balance", "/api/v5/account/config"]
    assert recorder.requests[0].headers["OK-ACCESS-PASSPHRASE"] == OKX_PASSPHRASE
    assert snapshot == PermissionSnapshot(
        wallet_permissions=frozenset(), read_only=False, account_id=OKX_UID
    )


async def test_okx_inspector_a_key_without_trade_is_read_only() -> None:
    recorder = Recorder(_okx_answer(config=_okx_config(perm="read_only")))

    snapshot = await _okx(recorder).inspect(_okx_credential())

    assert snapshot.read_only is True
    assert snapshot.wallet_permissions == frozenset()


@pytest.mark.parametrize(
    ("perm", "beyond"),
    [("read_only,trade,withdraw", {"withdraw"}), ("read_only, trade ,transfer", {"transfer"})],
)
async def test_okx_inspector_reports_every_permission_beyond_read_and_trade(
    perm: str, beyond: set[str]
) -> None:
    """``withdraw`` and any token not known here land in ``wallet_permissions``,
    which ``evaluate_key`` refuses: an unknown permission is never read as harmless."""
    recorder = Recorder(_okx_answer(config=_okx_config(perm=perm)))

    snapshot = await _okx(recorder).inspect(_okx_credential())

    assert snapshot.wallet_permissions == frozenset(beyond)
    assert snapshot.read_only is False


@pytest.mark.parametrize("perm", [None, "", "   ", 7, ["read_only", "trade"]])
async def test_okx_inspector_unusable_perm_is_none_and_warns_once_naming_the_exchange(
    perm: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_okx_answer(config=_okx_config(perm=perm)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _okx(recorder).inspect(_okx_credential())

    assert snapshot.wallet_permissions is None
    assert snapshot.read_only is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "okx" in warnings[0].getMessage()
    assert "perm" in warnings[0].getMessage()
    assert WHITELISTED_IP not in caplog.text


@pytest.mark.parametrize("uid", [None, "", "  ", 0, True, 1.5, "12ab"])
async def test_okx_inspector_a_payload_without_a_usable_uid_gives_none_and_warns_once(
    uid: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_okx_answer(config=_okx_config(uid=uid)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _okx(recorder).inspect(_okx_credential())

    assert snapshot.account_id is None
    assert snapshot.read_only is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "uid" in warnings[0].getMessage()


async def test_okx_inspector_a_complete_answer_logs_nothing_and_never_the_uid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        await _okx(Recorder(_okx_answer())).inspect(_okx_credential())

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert OKX_UID not in caplog.text


async def test_okx_inspector_a_key_without_its_passphrase_is_rejected_before_any_call() -> None:
    recorder = Recorder(_okx_answer())

    with pytest.raises(KeyRejected, match="passphrase"):
        await _okx(recorder).inspect(_okx_credential(passphrase=None))

    assert recorder.requests == []


@pytest.mark.parametrize("code", ["50100", "50101", "50105", "50111", "50113", "50114", "50119"])
@pytest.mark.parametrize("failing_path", ["/api/v5/account/balance", "/api/v5/account/config"])
@pytest.mark.parametrize("status", [200, 401])
async def test_okx_inspector_maps_auth_codes_to_key_rejected_on_either_call(
    code: str, failing_path: str, status: int
) -> None:
    refusal = {"code": code, "msg": f"Invalid OK-ACCESS-KEY {OKX_API_KEY}", "data": []}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == failing_path:
            return httpx.Response(status, json=refusal)
        return _okx_answer()(request)

    with pytest.raises(KeyRejected) as raised:
        await _okx(Recorder(answer)).inspect(_okx_credential())

    assert str(raised.value) == f"okx rejected the key (code {code})"


async def test_okx_inspector_maps_50110_to_key_rejected_naming_the_ip_binding() -> None:
    body = {"code": "50110", "msg": f"Your IP {WHITELISTED_IP} is not included", "data": []}
    recorder = Recorder(lambda _r: httpx.Response(401, json=body))

    with pytest.raises(KeyRejected) as raised:
        await _okx(recorder).inspect(_okx_credential())

    assert str(raised.value) == (
        "okx rejected the key (code 50110): the source IP is not bound to this key"
    )


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503, text="upstream down"),
        httpx.Response(403, text="<html>error code: 1010</html>"),
        httpx.Response(200, json={"code": "50102", "msg": "Timestamp request expired"}),
        httpx.Response(200, json={"code": "0", "data": {"not": "a list"}}),
    ],
)
async def test_okx_inspector_maps_everything_else_to_venue_unreachable(
    answer: httpx.Response,
) -> None:
    with pytest.raises(VenueUnreachable) as raised:
        await _okx(Recorder(lambda _r: answer)).inspect(_okx_credential())

    assert WHITELISTED_IP not in str(raised.value)


async def test_okx_inspector_maps_a_transport_failure_to_venue_unreachable() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(VenueUnreachable):
        await _okx(Recorder(refuse)).inspect(_okx_credential())


# --- BingX -----------------------------------------------------------------

BINGX_UID = 1234567
"""A made-up 7-digit BingX ``uid``, the length probe BX.1 saw."""

BINGX_BALANCE_PATH = "/openApi/swap/v3/user/balance"
BINGX_PERMISSIONS_PATH = "/openApi/v1/account/apiPermissions"
BINGX_UID_PATH = "/openApi/account/v1/uid"


def _bingx_permissions(permissions: object = (1, 2, 3, 4)) -> dict[str, Any]:
    """BX.1's ``apiPermissions`` shape: bare, no envelope, codes as integers."""
    body: dict[str, Any] = {"ipAddresses": [WHITELISTED_IP], "apiKey": API_KEY, "note": ""}
    if permissions is not None:
        body["permissions"] = list(permissions) if isinstance(permissions, tuple) else permissions
    return body


def _bingx_uid(uid: object = BINGX_UID) -> dict[str, Any]:
    data: dict[str, Any] = {"accountStatus": 0}
    if uid is not None:
        data["uid"] = uid
    return {"code": 0, "msg": "", "data": data}


BINGX_BALANCE: dict[str, Any] = {
    "code": 0,
    "msg": "",
    "data": [{"asset": "USDT", "balance": "0.0000", "availableMargin": "0.0000"}],
}


def _bingx_answer(
    permissions: dict[str, Any] | None = None, uid: dict[str, Any] | None = None
) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == BINGX_BALANCE_PATH:
            return httpx.Response(200, json=BINGX_BALANCE)
        if request.url.path == BINGX_PERMISSIONS_PATH:
            return httpx.Response(200, json=permissions or _bingx_permissions())
        if request.url.path == BINGX_UID_PATH:
            return httpx.Response(200, json=uid or _bingx_uid())
        return httpx.Response(200, json={"code": 100400, "msg": "unexpected path"})

    return answer


def _bingx(recorder: Recorder) -> BingxKeyInspector:
    return BingxKeyInspector(
        base_url="https://bingx.test",
        timeout_seconds=5,
        clock=FrozenClock(),
        transport=httpx.MockTransport(recorder),
    )


async def test_bingx_inspector_reads_the_balance_then_the_permissions_then_the_uid() -> None:
    recorder = Recorder(_bingx_answer())

    snapshot = await _bingx(recorder).inspect(_credential("bingx"))

    assert recorder.methods == ["GET", "GET", "GET"]
    assert recorder.paths == [BINGX_BALANCE_PATH, BINGX_PERMISSIONS_PATH, BINGX_UID_PATH]
    assert recorder.requests[0].headers["X-BX-APIKEY"] == API_KEY
    assert snapshot == PermissionSnapshot(
        wallet_permissions=frozenset({"AccountTransfer"}),
        read_only=False,
        account_id=str(BINGX_UID),
    )


@pytest.mark.parametrize(
    ("codes", "wallet", "read_only"),
    [
        ([2], set(), True),
        ([1, 2], set(), True),
        ([2, 3], set(), False),
        ([1, 2, 3, 4, 7], {"AccountTransfer", "SubMemberTransfer"}, False),
        ([2, 3, 5], {"Withdraw"}, False),
        ([2, 3, 6], {"bingx permission code 6"}, False),
    ],
)
async def test_bingx_inspector_maps_the_permission_codes(
    codes: list[int], wallet: set[str], read_only: bool
) -> None:
    """1 (spot trade) and 2 (read) are dropped; 3 (perpetual trade) is what
    makes a key trade-capable; 4 and 7 are the transfers the allowlist accepts;
    5 (withdraw) and any code not known here land in ``wallet_permissions`` under
    a name the policy refuses."""
    recorder = Recorder(_bingx_answer(permissions=_bingx_permissions(codes)))

    snapshot = await _bingx(recorder).inspect(_credential("bingx"))

    assert snapshot.wallet_permissions == frozenset(wallet)
    assert snapshot.read_only is read_only


@pytest.mark.parametrize("permissions", [None, [], "1,2,3", [2, "3"], [2, True], {"3": 1}])
async def test_bingx_inspector_unusable_permissions_are_none_and_warn_once(
    permissions: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_bingx_answer(permissions=_bingx_permissions(permissions)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _bingx(recorder).inspect(_credential("bingx"))

    assert snapshot.wallet_permissions is None
    assert snapshot.read_only is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "bingx" in warnings[0].getMessage()
    assert "permissions" in warnings[0].getMessage()
    assert WHITELISTED_IP not in caplog.text
    assert API_KEY not in caplog.text


@pytest.mark.parametrize(
    "uid", [None, "", " ", 0, -5, True, 1.5, "12ab", "²", "١٢٣"]
)
async def test_bingx_inspector_a_payload_without_a_usable_uid_gives_none_and_warns_once(
    uid: object, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder(_bingx_answer(uid=_bingx_uid(uid)))

    with caplog.at_level(logging.WARNING):
        snapshot = await _bingx(recorder).inspect(_credential("bingx"))

    assert snapshot.account_id is None
    assert snapshot.read_only is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "uid" in warnings[0].getMessage()


async def test_bingx_inspector_reads_a_uid_sent_as_digits_in_a_string() -> None:
    recorder = Recorder(_bingx_answer(uid=_bingx_uid(" 7654321 ")))

    snapshot = await _bingx(recorder).inspect(_credential("bingx"))

    assert snapshot.account_id == "7654321"


async def test_bingx_inspector_a_complete_answer_logs_nothing_and_never_the_uid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        await _bingx(Recorder(_bingx_answer())).inspect(_credential("bingx"))

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert str(BINGX_UID) not in caplog.text


@pytest.mark.parametrize("code", [100001, 100004, 100413])
@pytest.mark.parametrize(
    "failing_path", [BINGX_BALANCE_PATH, BINGX_PERMISSIONS_PATH, BINGX_UID_PATH]
)
async def test_bingx_inspector_maps_auth_codes_to_key_rejected_on_any_call(
    code: int, failing_path: str
) -> None:
    refusal = {"code": code, "msg": f"refused for key {API_KEY}"}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == failing_path:
            return httpx.Response(200, json=refusal)
        return _bingx_answer()(request)

    with pytest.raises(KeyRejected) as raised:
        await _bingx(Recorder(answer)).inspect(_credential("bingx"))

    assert str(raised.value) == f"bingx rejected the key (code {code})"


async def test_bingx_inspector_maps_100419_to_key_rejected_naming_the_ip_list() -> None:
    body = {"code": 100419, "msg": f"your ip {WHITELISTED_IP} is not in the whitelist"}
    recorder = Recorder(lambda _r: httpx.Response(200, json=body))

    with pytest.raises(KeyRejected) as raised:
        await _bingx(recorder).inspect(_credential("bingx"))

    assert str(raised.value) == (
        "bingx rejected the key (code 100419): the source IP is not in this key's IP list"
    )


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503, text="upstream down"),
        httpx.Response(403, text="<html>blocked</html>"),
        httpx.Response(200, json={"code": 100410, "msg": f"rate limited {WHITELISTED_IP}"}),
        httpx.Response(200, json={"code": 0, "data": {"not": "a list"}}),
    ],
)
async def test_bingx_inspector_maps_everything_else_to_venue_unreachable(
    answer: httpx.Response,
) -> None:
    with pytest.raises(VenueUnreachable) as raised:
        await _bingx(Recorder(lambda _r: answer)).inspect(_credential("bingx"))

    assert WHITELISTED_IP not in str(raised.value)


async def test_bingx_inspector_maps_a_transport_failure_to_venue_unreachable() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(VenueUnreachable):
        await _bingx(Recorder(refuse)).inspect(_credential("bingx"))


# --- structure and registry -------------------------------------------------


@pytest.mark.parametrize("module", [bybit_module, binance_module, okx_module, bingx_module])
def test_inspector_modules_cannot_reach_a_writing_client(module: Any) -> None:
    """Structural: no trade client import, no POST in the source."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any("trade_client" in name for name in imported)
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not calls & {"post", "put", "delete", "patch", "sign_post"}


def test_registry_dispatches_by_exchange_unserved_raises() -> None:
    recorder = Recorder(lambda _r: httpx.Response(200, json={}))
    bybit, binance = _bybit(recorder), _binance(recorder)
    registry = KeyInspectorRegistry({"bybit": bybit, "binance": binance})

    assert registry.for_exchange("bybit") is bybit
    assert registry.for_exchange("binance") is binance
    with pytest.raises(UnservedExchange, match="pionex"):
        registry.for_exchange("pionex")


def test_the_settings_registry_serves_okx_against_its_configured_host() -> None:
    settings = Settings(_env_file=None, okx_base_url="https://okx.test")  # type: ignore[call-arg]

    inspector = KeyInspectorRegistry.for_settings(settings, FrozenClock()).for_exchange("okx")

    assert isinstance(inspector, OkxKeyInspector)
    assert inspector.base_url == "https://okx.test"


def test_the_settings_registry_serves_bingx_against_its_configured_host() -> None:
    settings = Settings(_env_file=None, bingx_base_url="https://bingx.test")  # type: ignore[call-arg]

    inspector = KeyInspectorRegistry.for_settings(settings, FrozenClock()).for_exchange("bingx")

    assert isinstance(inspector, BingxKeyInspector)
    assert inspector.base_url == "https://bingx.test"
