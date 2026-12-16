"""The GET-only BingX client: the key's permissions, the account's uid and the
perpetual wallet's balances. Shapes from probe BX.1, never a real payload."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.read_client import (
    API_PERMISSIONS_PATH,
    BALANCE_PATH,
    FUND_BALANCE_PATH,
    SPOT_BALANCE_PATH,
    UID_PATH,
    BingxAssetBalance,
    BingxCurrencyBalance,
    BingxReadOnlyClient,
)


class FakeTransport:
    """Answers per path, and remembers which call shape asked."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self._answers = answers
        self.calls: list[tuple[str, str]] = []

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        self.calls.append(("get", path))
        return self._answers[path]

    async def get_bare(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        self.calls.append(("get_bare", path))
        return self._answers[path]


def _row(**over: Any) -> dict[str, Any]:
    """A v3 balance row as BX.1 saw it: ``frozenMargin``, not the docs' ``freezedMargin``."""
    row: dict[str, Any] = {
        "asset": "USDT",
        "balance": "25.5000",
        "equity": "25.5000",
        "unrealizedProfit": "0.0000",
        "availableMargin": "20.2500",
        "usedMargin": "5.2500",
        "frozenMargin": "0.0000",
        "shortUid": "1234567",
        "userId": "1000000000000000001",
    }
    row.update(over)
    return row


async def test_balances_read_the_balance_and_the_available_margin_of_every_coin() -> None:
    usdc = _row(asset="USDC", balance=3, availableMargin=3)
    transport = FakeTransport({BALANCE_PATH: [_row(), usdc]})

    balances = await BingxReadOnlyClient(transport).balances()

    assert balances == [
        BingxCurrencyBalance(asset="USDT", balance=Decimal("25.5"), available=Decimal("20.25")),
        BingxCurrencyBalance(asset="USDC", balance=Decimal(3), available=Decimal(3)),
    ]
    assert transport.calls == [("get", BALANCE_PATH)]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("balance", None),
        ("balance", ""),
        ("balance", "NaN"),
        ("availableMargin", True),
        ("availableMargin", "abc"),
        ("asset", None),
    ],
)
async def test_an_unreadable_balance_row_is_an_error_never_zero(field: str, value: Any) -> None:
    transport = FakeTransport({BALANCE_PATH: [_row(**{field: value})]})

    with pytest.raises(BingxApiError, match=field if field != "asset" else "asset"):
        await BingxReadOnlyClient(transport).balances()


async def test_a_balance_answer_that_is_not_a_list_is_an_error() -> None:
    transport = FakeTransport({BALANCE_PATH: {"balance": _row()}})

    with pytest.raises(BingxApiError, match="list"):
        await BingxReadOnlyClient(transport).balances()


async def test_the_permissions_are_read_bare_and_returned_unparsed() -> None:
    body = {"permissions": [1, 2, 3, 4], "ipAddresses": ["203.0.113.7"], "note": ""}
    transport = FakeTransport({API_PERMISSIONS_PATH: body})

    assert await BingxReadOnlyClient(transport).api_permissions() == body
    assert transport.calls == [("get_bare", API_PERMISSIONS_PATH)]


async def test_the_uid_is_read_from_the_envelope() -> None:
    transport = FakeTransport({UID_PATH: {"uid": 1234567, "accountStatus": 0}})

    assert await BingxReadOnlyClient(transport).account_uid() == {
        "uid": 1234567,
        "accountStatus": 0,
    }
    assert transport.calls == [("get", UID_PATH)]


async def test_a_uid_answer_that_is_not_an_object_is_an_error() -> None:
    transport = FakeTransport({UID_PATH: [1234567]})

    with pytest.raises(BingxApiError, match="object"):
        await BingxReadOnlyClient(transport).account_uid()


def _asset(**over: Any) -> dict[str, Any]:
    """One coin of the funding or spot account, as BingX's reference documents it."""
    row: dict[str, Any] = {"asset": "USDT", "free": "40.5", "locked": "1.25"}
    row.update(over)
    return row


ACCOUNT_READS = [
    ("fund_balances", FUND_BALANCE_PATH, "assets"),
    ("spot_balances", SPOT_BALANCE_PATH, "balances"),
]
"""Each read, its path, and the key its list sits under (``assets`` for the funding account)."""


@pytest.mark.parametrize(("method", "path", "key"), ACCOUNT_READS)
async def test_the_funding_and_spot_accounts_read_free_and_locked_per_coin(
    method: str, path: str, key: str
) -> None:
    transport = FakeTransport({path: {key: [_asset(), _asset(asset="BTC", free=0, locked="0")]}})

    balances = await getattr(BingxReadOnlyClient(transport), method)()

    assert balances == [
        BingxAssetBalance(asset="USDT", free=Decimal("40.5"), locked=Decimal("1.25")),
        BingxAssetBalance(asset="BTC", free=Decimal(0), locked=Decimal(0)),
    ]
    assert transport.calls == [("get", path)]


@pytest.mark.parametrize(("method", "path", "key"), ACCOUNT_READS)
@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        {},
        {"other": []},
        "list",
        [_asset(free="abc")],
        [_asset(locked=None)],
        [_asset(free=True)],
        [_asset(asset="")],
    ],
)
async def test_an_unreadable_funding_or_spot_answer_is_an_error_never_zero(
    method: str, path: str, key: str, answer: Any
) -> None:
    data = {key: answer} if isinstance(answer, list) and answer else answer
    transport = FakeTransport({path: data})

    with pytest.raises(BingxApiError, match=path):
        await getattr(BingxReadOnlyClient(transport), method)()
