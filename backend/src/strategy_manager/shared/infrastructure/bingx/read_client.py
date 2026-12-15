"""GET-only BingX client: the key's permissions, the account's id, the
perpetual wallet's balances, and the funding and spot accounts' balances
(what a transfer into the perpetual wallet moves from).

It has no method that writes, and the key inspector builds only this one.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Protocol

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError

API_PERMISSIONS_PATH: Final = "/openApi/v1/account/apiPermissions"
UID_PATH: Final = "/openApi/account/v1/uid"
BALANCE_PATH: Final = "/openApi/swap/v3/user/balance"
FUND_BALANCE_PATH: Final = "/openApi/fund/v1/account/balance"
SPOT_BALANCE_PATH: Final = "/openApi/spot/v1/account/balance"


class BingxReadTransport(Protocol):
    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any: ...

    async def get_bare(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class BingxCurrencyBalance:
    """One coin of the perpetual wallet, in its own units.

    ``balance`` is the wallet balance; ``available`` is ``availableMargin``,
    what an opening can still use. ``equity`` is not read: whether it is a USD
    valuation was left open by probe BX.1 (every amount was zero), and rule 7
    forbids reading one as the coin.
    """

    asset: str
    balance: Decimal
    available: Decimal


@dataclass(frozen=True, slots=True)
class BingxAssetBalance:
    """One coin of the funding or the spot account, in its own units."""

    asset: str
    free: Decimal
    locked: Decimal


class BingxReadOnlyClient:
    def __init__(self, transport: BingxReadTransport) -> None:
        self._transport = transport

    async def api_permissions(self) -> Mapping[str, Any]:
        """``apiPermissions`` verbatim: ``permissions`` (integer codes),
        ``ipAddresses``, ``apiKey`` and ``note``. Unparsed; the caller reads
        what it needs and never logs the rest."""
        return await self._transport.get_bare(API_PERMISSIONS_PATH)

    async def account_uid(self) -> Mapping[str, Any]:
        """``uid`` and ``accountStatus``, unparsed."""
        data = await self._transport.get(UID_PATH)
        if not isinstance(data, dict):
            raise BingxApiError(f"GET {UID_PATH} returned no object")
        return data

    async def balances(self) -> list[BingxCurrencyBalance]:
        """Every coin of the perpetual wallet the venue lists (USDT and USDC in
        BX.1). A listed coin whose figures cannot be read is an error, never zero."""
        data = await self._transport.get(BALANCE_PATH)
        if not isinstance(data, list):
            raise BingxApiError(f"GET {BALANCE_PATH} returned no list")
        return [_balance(row) for row in data]

    async def fund_balances(self) -> list[BingxAssetBalance]:
        """Every coin of the funding account, listed under ``assets``."""
        return await self._asset_balances(FUND_BALANCE_PATH, "assets")

    async def spot_balances(self) -> list[BingxAssetBalance]:
        """Every coin of the spot account, listed under ``balances``."""
        return await self._asset_balances(SPOT_BALANCE_PATH, "balances")

    async def _asset_balances(self, path: str, key: str) -> list[BingxAssetBalance]:
        data = await self._transport.get(path)
        rows = data.get(key) if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise BingxApiError(f"GET {path} returned no {key} list")
        return [_asset_balance(path, row) for row in rows]


def _asset_balance(path: str, row: Any) -> BingxAssetBalance:
    if not isinstance(row, dict) or not isinstance(row.get("asset"), str) or not row["asset"]:
        raise BingxApiError(f"GET {path} returned a row with no asset")
    return BingxAssetBalance(
        asset=row["asset"],
        free=_decimal(row, "free", path),
        locked=_decimal(row, "locked", path),
    )


def _balance(row: Any) -> BingxCurrencyBalance:
    if not isinstance(row, dict) or not isinstance(row.get("asset"), str) or not row["asset"]:
        raise BingxApiError(f"GET {BALANCE_PATH} returned a row with no asset")
    return BingxCurrencyBalance(
        asset=row["asset"],
        balance=_decimal(row, "balance"),
        available=_decimal(row, "availableMargin"),
    )


def _decimal(row: Mapping[str, Any], field: str, path: str = BALANCE_PATH) -> Decimal:
    """A string, or a number BingX might send unquoted; never a bool."""
    value = row.get(field)
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise InvalidOperation
        text = str(value).strip()
        if not text:
            raise InvalidOperation
        number = Decimal(text)
        if not number.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise BingxApiError(
            f"GET {path} returned an unreadable {field} for {row.get('asset')}"
        ) from None
    return number
