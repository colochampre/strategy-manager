"""The BingX transport: the ``{code, msg, data}`` envelope is the contract.

Business errors arrive over HTTP 200 with a non-zero ``code`` (probe BX.1), so
the code is read, never the status alone. The key-permission read is documented
and observed WITHOUT the envelope, and only the call that asks for that shape
accepts it. Every kept message is redacted.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials, BingxSigner
from strategy_manager.shared.infrastructure.bingx.transport import (
    BingxPublicTransport,
    BingxTransport,
)

API_KEY = "Zq8VbN3kT6wR1yH5mJ2cX9pL4sD7fG0aE3uI6oK8nB1vC5xM"
API_SECRET = "FAKE-BINGX-SECRET"
CALLER_IP = "203.0.113.7"
ACCOUNT_UID = "1234567"


class FrozenClock:
    def now(self) -> datetime:
        return datetime(2025, 12, 15, 12, 0, 0, tzinfo=UTC)


def _transport(answer: Callable[[httpx.Request], httpx.Response]) -> BingxTransport:
    http = httpx.AsyncClient(base_url="https://bingx.test", transport=httpx.MockTransport(answer))
    signer = BingxSigner(BingxCredentials(api_key=API_KEY, api_secret=API_SECRET), FrozenClock())
    return BingxTransport(http, signer)


def _answer(status: int, body: Any) -> Callable[[httpx.Request], httpx.Response]:
    def answer(_request: httpx.Request) -> httpx.Response:
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    return answer


async def test_a_success_returns_the_data_and_sends_the_signed_query_and_key() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": [{"asset": "USDT"}]})

    data = await _transport(answer).get("/openApi/swap/v3/user/balance", {"symbol": "SOL-USDT"})

    assert data == [{"asset": "USDT"}]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/openApi/swap/v3/user/balance"
    query = seen[0].url.query.decode()
    assert query.startswith("symbol=SOL-USDT&timestamp=1765800000000&signature=")
    assert seen[0].headers["X-BX-APIKEY"] == API_KEY


async def test_a_post_sends_the_signed_query_with_no_body_and_returns_the_data() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": {"tranId": "1"}})

    data = await _transport(answer).post(
        "/openApi/api/asset/v1/transfer", {"asset": "USDT", "amount": "5"}
    )

    assert data == {"tranId": "1"}
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/openApi/api/asset/v1/transfer"
    query = seen[0].url.query.decode()
    assert query.startswith("amount=5&asset=USDT&timestamp=1765800000000&signature=")
    assert seen[0].content == b""
    assert seen[0].headers["X-BX-APIKEY"] == API_KEY


async def test_a_json_value_reaches_the_wire_encoded_once() -> None:
    """The signer URL-encodes values when one holds JSON; httpx must send that query as-is,
    neither decoding it nor encoding its ``%`` a second time."""
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": {"order": {}}})

    await _transport(answer).post(
        "/openApi/swap/v2/trade/order", {"stopLoss": '{"stopPrice":180.5}', "symbol": "SOL-USDT"}
    )

    query = seen[0].url.query.decode()
    assert query.startswith(
        "stopLoss=%7B%22stopPrice%22%3A180.5%7D&symbol=SOL-USDT&timestamp=1765800000000&signature="
    )


async def test_a_delete_sends_the_signed_query_with_no_body_and_returns_the_data() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": {"order": {"a": 1}}})

    data = await _transport(answer).delete(
        "/openApi/swap/v2/trade/order", {"symbol": "SOL-USDT", "orderId": "42"}
    )

    assert data == {"order": {"a": 1}}
    assert seen[0].method == "DELETE"
    assert seen[0].url.path == "/openApi/swap/v2/trade/order"
    query = seen[0].url.query.decode()
    assert query.startswith("orderId=42&symbol=SOL-USDT&timestamp=1765800000000&signature=")
    assert seen[0].content == b""
    assert seen[0].headers["X-BX-APIKEY"] == API_KEY


async def test_a_delete_refusal_keeps_its_code_and_a_redacted_message() -> None:
    body = {"code": 109421, "msg": f"order not exist for key {API_KEY} from {CALLER_IP}"}

    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(200, body)).delete("/openApi/swap/v2/trade/order", {})

    assert raised.value.code == "109421"
    for kept in (CALLER_IP, API_KEY):
        assert kept not in str(raised.value)


async def test_a_post_refusal_keeps_its_code_and_a_redacted_message() -> None:
    body = {"code": 100004, "msg": f"permission denied for key {API_KEY} from {CALLER_IP}"}

    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(200, body)).post("/openApi/api/asset/v1/transfer", {})

    assert raised.value.code == "100004"
    for kept in (CALLER_IP, API_KEY):
        assert kept not in str(raised.value)


@pytest.mark.parametrize("status", [200, 401])
async def test_a_refusal_keeps_its_code_and_a_redacted_message(status: int) -> None:
    body = {
        "code": 100419,
        "msg": f"your ip {CALLER_IP} is not in the whitelist of key {API_KEY} uid {ACCOUNT_UID}",
    }

    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(status, body)).get("/openApi/account/v1/uid")

    assert raised.value.code == "100419"
    assert raised.value.http_status == (None if status == 200 else status)
    for kept in (CALLER_IP, API_KEY, ACCOUNT_UID):
        assert kept not in str(raised.value)
    assert "whitelist" in str(raised.value)


@pytest.mark.parametrize(
    ("status", "body"),
    [(503, "upstream down"), (200, "<html>blocked</html>"), (200, {"not": "the envelope"})],
)
async def test_an_answer_that_is_not_the_envelope_has_no_code(status: int, body: Any) -> None:
    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(status, body)).get("/openApi/account/v1/uid")

    assert raised.value.code is None
    assert raised.value.http_status == (None if status == 200 else status)


async def test_a_transport_failure_keeps_only_the_exception_class() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {CALLER_IP}")

    with pytest.raises(BingxApiError) as raised:
        await _transport(refuse).get("/openApi/account/v1/uid")

    assert raised.value.code is None
    assert str(raised.value) == "GET /openApi/account/v1/uid failed: ConnectError"


async def test_the_bare_read_returns_a_body_without_the_envelope() -> None:
    body = {"permissions": [1, 2, 3], "ipAddresses": [CALLER_IP], "apiKey": API_KEY}

    data = await _transport(_answer(200, body)).get_bare("/openApi/v1/account/apiPermissions")

    assert data == body


async def test_the_bare_read_still_refuses_an_envelope_that_names_a_failure() -> None:
    body = {"code": 100413, "msg": "Incorrect apiKey"}

    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(200, body)).get_bare("/openApi/v1/account/apiPermissions")

    assert raised.value.code == "100413"


@pytest.mark.parametrize(("status", "body"), [(401, {"permissions": [2]}), (200, ["a list"])])
async def test_the_bare_read_refuses_an_error_status_or_a_body_that_is_not_an_object(
    status: int, body: Any
) -> None:
    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(status, body)).get_bare("/openApi/v1/account/apiPermissions")

    assert raised.value.code is None


async def test_a_public_read_sends_the_plain_query_with_no_signature_and_no_key() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": [{"symbol": "SOL-USDT"}]})

    data = await _transport(answer).get_public(
        "/openApi/swap/v2/quote/contracts", {"symbol": "SOL-USDT"}
    )

    assert data == [{"symbol": "SOL-USDT"}]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/openApi/swap/v2/quote/contracts"
    assert seen[0].url.query.decode() == "symbol=SOL-USDT"
    assert "X-BX-APIKEY" not in seen[0].headers


async def test_a_public_refusal_keeps_its_code_and_a_redacted_message() -> None:
    body = {"code": 109400, "msg": f"bad symbol from {CALLER_IP}"}

    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(200, body)).get_public("/openApi/swap/v2/quote/contracts")

    assert raised.value.code == "109400"
    assert CALLER_IP not in str(raised.value)


async def test_a_public_read_refuses_a_body_that_is_not_the_envelope() -> None:
    with pytest.raises(BingxApiError) as raised:
        await _transport(_answer(200, {"not": "the envelope"})).get_public("/x")

    assert raised.value.code is None


def _public(answer: Callable[[httpx.Request], httpx.Response]) -> BingxPublicTransport:
    """The keyless transport the catalogue and the price sources build on: it is given no
    signer, so it has nothing to sign with and no key to leak."""
    http = httpx.AsyncClient(base_url="https://bingx.test", transport=httpx.MockTransport(answer))
    return BingxPublicTransport(http)


async def test_the_keyless_transport_sends_the_query_as_given_with_no_key_or_signature() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "", "data": {"markPrice": "53.8"}})

    data = await _public(answer).get("/openApi/swap/v2/quote/premiumIndex", {"symbol": "SOL-USDT"})

    assert data == {"markPrice": "53.8"}
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/openApi/swap/v2/quote/premiumIndex"
    assert seen[0].url.query.decode() == "symbol=SOL-USDT"
    assert "X-BX-APIKEY" not in seen[0].headers


async def test_a_keyless_refusal_keeps_its_code_and_a_redacted_message() -> None:
    body = {"code": 109400, "msg": f"bad symbol from {CALLER_IP}"}

    with pytest.raises(BingxApiError) as raised:
        await _public(_answer(200, body)).get("/openApi/swap/v2/quote/contracts")

    assert raised.value.code == "109400"
    assert CALLER_IP not in str(raised.value)


async def test_a_keyless_read_refuses_a_body_that_is_not_the_envelope() -> None:
    with pytest.raises(BingxApiError) as raised:
        await _public(_answer(200, {"not": "the envelope"})).get("/x")

    assert raised.value.code is None
