"""OKX V5 signing, transport and redaction.

The keys below are made up (rule 1). Requests go through ``httpx.MockTransport``.
"""

import base64
import hmac
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import httpx
import pytest

from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.http import (
    IPV4_ONLY,
    USER_AGENT,
    okx_http_client,
)
from strategy_manager.shared.infrastructure.okx.redaction import redact
from strategy_manager.shared.infrastructure.okx.signer import (
    KEY_HEADER,
    PASSPHRASE_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    OkxCredentials,
    OkxSigner,
)
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport

API_KEY = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
API_SECRET = "FAKE-OKX-SECRET"
PASSPHRASE = "FAKE-OKX-PASSPHRASE"
FROZEN_NOW = datetime(2026, 12, 10, 12, 0, 0, 715000, tzinfo=UTC)
FROZEN_TEXT = "2026-12-10T12:00:00.715Z"


class FrozenClock:
    def now(self) -> datetime:
        return FROZEN_NOW


def _signer() -> OkxSigner:
    return OkxSigner(OkxCredentials(API_KEY, API_SECRET, PASSPHRASE), FrozenClock())


def _expected(message: str) -> str:
    digest = hmac.new(API_SECRET.encode(), message.encode(), sha256).digest()
    return base64.b64encode(digest).decode()


# --- signer ------------------------------------------------------------------


def test_a_get_signs_timestamp_method_path_and_query_in_base64() -> None:
    signed = _signer().sign_get("/api/v5/account/balance", {"ccy": "USDT"})

    assert signed.path_with_query == "/api/v5/account/balance?ccy=USDT"
    assert signed.headers[SIGNATURE_HEADER] == _expected(
        f"{FROZEN_TEXT}GET/api/v5/account/balance?ccy=USDT"
    )


def test_a_get_without_parameters_signs_the_bare_path() -> None:
    signed = _signer().sign_get("/api/v5/account/config")

    assert signed.path_with_query == "/api/v5/account/config"
    assert signed.headers[SIGNATURE_HEADER] == _expected(f"{FROZEN_TEXT}GET/api/v5/account/config")


def test_a_post_signs_the_body_it_sends() -> None:
    body = '{"instId":"SOL-USDT-SWAP","lever":"3","mgnMode":"isolated"}'

    signed = _signer().sign_post("/api/v5/account/set-leverage", body)

    assert signed.body == body
    assert signed.headers[SIGNATURE_HEADER] == _expected(
        f"{FROZEN_TEXT}POST/api/v5/account/set-leverage{body}"
    )


def test_the_headers_carry_key_passphrase_and_an_iso_millisecond_timestamp() -> None:
    headers = _signer().sign_get("/api/v5/account/config").headers

    assert headers[KEY_HEADER] == API_KEY
    assert headers[PASSPHRASE_HEADER] == PASSPHRASE
    assert headers[TIMESTAMP_HEADER] == FROZEN_TEXT


@pytest.mark.parametrize(
    ("key", "secret", "passphrase"),
    [("", API_SECRET, PASSPHRASE), (API_KEY, "", PASSPHRASE), (API_KEY, API_SECRET, "")],
)
def test_credentials_refuse_an_empty_part(key: str, secret: str, passphrase: str) -> None:
    with pytest.raises(InvariantViolation):
        OkxCredentials(key, secret, passphrase)


def test_credentials_repr_shows_the_last_four_of_the_key_and_nothing_else() -> None:
    text = repr(OkxCredentials(API_KEY, API_SECRET, PASSPHRASE))

    assert "***e1f0" in text
    assert API_SECRET not in text
    assert PASSPHRASE not in text
    assert API_KEY not in text


# --- redaction ---------------------------------------------------------------


def test_redact_masks_a_uuid_an_ipv4_and_an_ipv6_address() -> None:
    message = (
        f"API key {API_KEY} rejected; your IP 203.0.113.7 or "
        "2001:db8:85a3::8a2e:370:7334 is not in the whitelist"
    )

    text = redact(message)

    assert API_KEY not in text
    assert "203.0.113.7" not in text
    assert "2001:db8:85a3::8a2e:370:7334" not in text
    assert "is not in the whitelist" in text


def test_redact_leaves_codes_amounts_and_symbols_alone() -> None:
    message = "50113 Invalid signature for SOL-USDT-SWAP at 12.5"

    assert redact(message) == message


# --- transport ---------------------------------------------------------------


def _transport(answer: httpx.Response) -> tuple[OkxTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer

    http = okx_http_client(
        base_url="https://okx.test", timeout_seconds=5, transport=httpx.MockTransport(handler)
    )
    return OkxTransport(http, _signer()), seen


async def test_a_zero_code_returns_the_data_list() -> None:
    transport, seen = _transport(
        httpx.Response(200, json={"code": "0", "msg": "", "data": [{"uid": "1"}]})
    )

    assert await transport.get("/api/v5/account/config") == [{"uid": "1"}]
    assert seen[0].url.raw_path == b"/api/v5/account/config"
    assert seen[0].headers[SIGNATURE_HEADER] == _expected(
        f"{FROZEN_TEXT}GET/api/v5/account/config"
    )


async def test_every_request_carries_the_explicit_user_agent() -> None:
    transport, seen = _transport(httpx.Response(200, json={"code": "0", "data": []}))

    await transport.get("/api/v5/account/config")

    assert seen[0].headers["User-Agent"] == USER_AGENT


async def test_a_non_zero_code_over_200_is_an_error_with_the_code_and_a_redacted_message() -> None:
    transport, _ = _transport(
        httpx.Response(
            200, json={"code": "50110", "msg": "Your IP 203.0.113.7 is not included", "data": []}
        )
    )

    with pytest.raises(OkxApiError) as caught:
        await transport.get("/api/v5/account/config")

    assert caught.value.code == "50110"
    assert "203.0.113.7" not in str(caught.value)


async def test_an_error_status_with_an_envelope_keeps_the_code_and_the_status() -> None:
    transport, _ = _transport(
        httpx.Response(401, json={"code": "50111", "msg": f"Invalid OK-ACCESS-KEY {API_KEY}"})
    )

    with pytest.raises(OkxApiError) as caught:
        await transport.get("/api/v5/account/config")

    assert caught.value.code == "50111"
    assert caught.value.http_status == 401
    assert API_KEY not in str(caught.value)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(403, text="<html>error code: 1010</html>"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"code": "0", "data": {"not": "a list"}}),
    ],
)
async def test_an_unusable_answer_is_an_error_without_a_code(answer: httpx.Response) -> None:
    transport, _ = _transport(answer)

    with pytest.raises(OkxApiError) as caught:
        await transport.get("/api/v5/account/config")

    assert caught.value.code is None


async def test_a_transport_failure_is_an_error_without_a_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    http = okx_http_client(
        base_url="https://okx.test", timeout_seconds=5, transport=httpx.MockTransport(handler)
    )

    with pytest.raises(OkxApiError) as caught:
        await OkxTransport(http, _signer()).get("/api/v5/account/config")

    assert caught.value.code is None
    assert caught.value.http_status is None


async def test_a_post_sends_the_exact_compact_body_it_signed() -> None:
    transport, seen = _transport(httpx.Response(200, json={"code": "0", "data": []}))
    payload: dict[str, Any] = {"instId": "SOL-USDT-SWAP", "lever": "3"}

    await transport.post("/api/v5/account/set-leverage", payload)

    body = '{"instId":"SOL-USDT-SWAP","lever":"3"}'
    assert seen[0].content == body.encode()
    assert seen[0].headers["Content-Type"] == "application/json"
    assert seen[0].headers[SIGNATURE_HEADER] == _expected(
        f"{FROZEN_TEXT}POST/api/v5/account/set-leverage{body}"
    )


# --- HTTP client ---------------------------------------------------------------


async def test_the_default_client_connects_over_ipv4_only() -> None:
    """A key bound to the VPS's IPv4 address is refused (50110) when the request
    leaves over IPv6, which is the VPS's default route to OKX. Binding the local
    side to 0.0.0.0 makes every connection IPv4."""
    async with okx_http_client(base_url="https://okx.test", timeout_seconds=5) as http:
        pool = http._transport._pool  # type: ignore[attr-defined]

        assert pool._local_address == IPV4_ONLY
    assert IPV4_ONLY == "0.0.0.0"


# --- per-item refusals ---------------------------------------------------------


async def test_a_refused_order_keeps_the_per_item_code_and_a_redacted_message() -> None:
    """OKX answers ``code 1`` with an empty ``msg`` and the reason on the row."""
    transport, _ = _transport(
        httpx.Response(
            200,
            json={
                "code": "1",
                "msg": "",
                "data": [{"sCode": "51008", "sMsg": f"Insufficient margin for {API_KEY}"}],
            },
        )
    )

    with pytest.raises(OkxApiError) as caught:
        await transport.post("/api/v5/trade/order", {"instId": "SOL-USDT-SWAP"})

    assert caught.value.code == "1"
    assert caught.value.item_code == "51008"
    assert caught.value.item_message == "Insufficient margin for ***"
    assert API_KEY not in str(caught.value)
    assert "51008" in str(caught.value)


async def test_a_key_that_does_not_trade_the_coin_surfaces_50123_at_http_401() -> None:
    transport, _ = _transport(
        httpx.Response(
            401,
            json={
                "code": "1",
                "msg": "",
                "data": [{"sCode": "50123", "sMsg": "No trading permission for the Crypto"}],
            },
        )
    )

    with pytest.raises(OkxApiError) as caught:
        await transport.post("/api/v5/trade/order", {"instId": "SOL-USDT-SWAP"})

    assert caught.value.item_code == "50123"
    assert caught.value.http_status == 401


async def test_an_error_without_rows_has_no_item_code() -> None:
    transport, _ = _transport(
        httpx.Response(200, json={"code": "51603", "msg": "Order does not exist", "data": []})
    )

    with pytest.raises(OkxApiError) as caught:
        await transport.get("/api/v5/trade/order")

    assert caught.value.code == "51603"
    assert caught.value.item_code is None
    assert caught.value.item_message is None
