"""The OKX read client: account configuration and per-currency balances.

Payload shapes follow what probe OKX.1 recorded (``openspec/changes/okx/tasks.md``),
reduced to the fields read; the values are made up.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.http import okx_http_client
from strategy_manager.shared.infrastructure.okx.read_client import (
    OkxCurrencyBalance,
    OkxReadOnlyClient,
)
from strategy_manager.shared.infrastructure.okx.signer import OkxCredentials, OkxSigner
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport


class FrozenClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


def _client(body: dict[str, Any]) -> tuple[OkxReadOnlyClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    http = okx_http_client(
        base_url="https://okx.test", timeout_seconds=5, transport=httpx.MockTransport(handler)
    )
    signer = OkxSigner(OkxCredentials("FAKE-KEY", "FAKE-SECRET", "FAKE-PASS"), FrozenClock())
    return OkxReadOnlyClient(OkxTransport(http, signer)), seen


def _detail(ccy: str = "USDT", cash: str = "5.664", avail: str = "5.664") -> dict[str, Any]:
    return {"ccy": ccy, "cashBal": cash, "availBal": avail, "eq": cash, "eqUsd": "5.659"}


async def test_account_config_is_the_first_entry_verbatim() -> None:
    config = {"uid": "100000000000000001", "acctLv": "2", "posMode": "net_mode"}
    client, seen = _client({"code": "0", "msg": "", "data": [config]})

    assert await client.account_config() == config
    assert seen[0].url.path == "/api/v5/account/config"


async def test_an_empty_account_config_is_an_error() -> None:
    client, _ = _client({"code": "0", "msg": "", "data": []})

    with pytest.raises(OkxApiError):
        await client.account_config()


async def test_balances_asks_for_the_currencies_and_reads_cash_and_available() -> None:
    client, seen = _client(
        {
            "code": "0",
            "data": [{"totalEq": "5.659", "details": [_detail(cash="7.5", avail="2.25")]}],
        }
    )

    balances = await client.balances(["USDT"])

    assert balances == [
        OkxCurrencyBalance(ccy="USDT", cash_balance=Decimal("7.5"), available=Decimal("2.25"))
    ]
    assert seen[0].url.path == "/api/v5/account/balance"
    assert seen[0].url.params["ccy"] == "USDT"


async def test_a_currency_the_account_does_not_hold_is_simply_absent() -> None:
    client, _ = _client({"code": "0", "data": [{"details": []}]})

    assert await client.balances(["USDT"]) == []


@pytest.mark.parametrize("avail", ["", "not a number", None])
async def test_an_unreadable_available_balance_is_an_error_not_a_zero(avail: str | None) -> None:
    """In spot mode OKX left ``availEq`` empty (probe OKX.1). An empty field read
    as zero would hide the fault; read as an error, the pool shows UNAVAILABLE."""
    detail = _detail()
    detail["availBal"] = avail
    client, _ = _client({"code": "0", "data": [{"details": [detail]}]})

    with pytest.raises(OkxApiError, match="availBal"):
        await client.balances(["USDT"])
