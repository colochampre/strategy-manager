"""GET-only OKX client: the account's configuration and its balances.

It has no method that writes, and the key inspector builds only this one.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.transport import OkxTransport

ACCOUNT_CONFIG_PATH: Final = "/api/v5/account/config"
ACCOUNT_BALANCE_PATH: Final = "/api/v5/account/balance"


@dataclass(frozen=True, slots=True)
class OkxCurrencyBalance:
    """One currency of the trading account, in its own units.

    ``cash_balance`` is ``cashBal``; ``available`` is ``availBal``, which in
    futures mode equalled ``availEq``, ``cashBal`` and ``eq`` with nothing open
    (probe OKX.1). ``eqUsd`` and ``totalEq`` are a USD valuation and are never
    read (rule 7).
    """

    ccy: str
    cash_balance: Decimal
    available: Decimal


class OkxReadOnlyClient:
    def __init__(self, transport: OkxTransport) -> None:
        self._transport = transport

    async def account_config(self) -> Mapping[str, Any]:
        """``account/config`` verbatim: ``uid``, ``perm``, ``acctLv``, ``posMode``
        and the key's bound ``ip``. Unparsed; the caller reads what it needs and
        never logs the rest."""
        return _first(await self._transport.get(ACCOUNT_CONFIG_PATH), ACCOUNT_CONFIG_PATH)

    async def balances(self, currencies: Sequence[str]) -> list[OkxCurrencyBalance]:
        """The asked currencies the account holds. One OKX omits is absent, not
        zero; a held one whose figures cannot be read is an error, never zero."""
        account = _first(
            await self._transport.get(ACCOUNT_BALANCE_PATH, {"ccy": ",".join(currencies)}),
            ACCOUNT_BALANCE_PATH,
        )
        details = account.get("details")
        if not isinstance(details, list):
            raise OkxApiError(f"GET {ACCOUNT_BALANCE_PATH} returned no details list")
        return [_balance(entry) for entry in details]


def _first(data: list[Any], path: str) -> Mapping[str, Any]:
    if not data or not isinstance(data[0], dict):
        raise OkxApiError(f"GET {path} returned no object")
    return data[0]


def _balance(entry: Any) -> OkxCurrencyBalance:
    if not isinstance(entry, dict) or not isinstance(entry.get("ccy"), str):
        raise OkxApiError(f"GET {ACCOUNT_BALANCE_PATH} returned a detail with no ccy")
    return OkxCurrencyBalance(
        ccy=entry["ccy"],
        cash_balance=_decimal(entry, "cashBal"),
        available=_decimal(entry, "availBal"),
    )


def _decimal(entry: Mapping[str, Any], field: str) -> Decimal:
    value = entry.get(field)
    try:
        if not isinstance(value, str) or not value.strip():
            raise InvalidOperation
        number = Decimal(value)
        if not number.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise OkxApiError(
            f"GET {ACCOUNT_BALANCE_PATH} returned an unreadable {field} for {entry.get('ccy')}"
        ) from None
    return number
