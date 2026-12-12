"""One OKX perpetual's trading rules, and the contract arithmetic.

**OKX sizes in CONTRACTS, not in the base coin.** Each instrument has its own
contract value (``ctVal``, in ``ctValCcy``): STX is 10 STX, SOL 1 SOL, BTC 0.01
BTC. Everywhere else this system keeps sizes in the base coin (as on Bybit and
Binance), so the conversion lives here, on the instrument, and the trade client
itself only speaks contracts. Forgetting ``ctVal`` opens ten times the
reservation on STX and a hundredth of it on BTC (probe OKX.1).

Only a ``linear`` USDT-settled perpetual whose contract is worth the base coin
is served, the one shape rule 5 maps onto the one OKX USDT pool: an inverse
instrument settles in coin, and a ``ctValCcy`` that is not the base coin would
make ``base_for`` return something that is not a base size.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any, Final

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal

LINEAR: Final = "linear"
SETTLEMENT_CURRENCY: Final = "USDT"
LIVE: Final = "live"


@dataclass(frozen=True, slots=True)
class OkxInstrument:
    """A served perpetual, as ``public/instruments`` reports it.

    ``tick_size`` is the price step a protective stop's trigger is rounded to.
    ``max_market_size`` is ``maxMktSz``, the cap on one market order, in contracts.
    """

    inst_id: str
    ct_val: Decimal
    lot_size: Decimal
    min_size: Decimal
    tick_size: Decimal
    max_market_size: Decimal
    state: str

    @classmethod
    def from_wire(cls, row: Mapping[str, Any]) -> "OkxInstrument":
        """Builds the instrument, or refuses one this system does not serve.

        Refusal is by ``OkxRuleRefusal`` and names the reason, because the
        operator's remedy differs: an inverse contract needs another market, a
        suspended one needs to wait.
        """
        inst_id = str(row.get("instId") or "")
        base_coin = inst_id.split("-")[0]
        if row.get("ctType") != LINEAR:
            raise OkxRuleRefusal(
                f"{inst_id} is a {row.get('ctType')} contract, not linear; only linear "
                "perpetuals are served"
            )
        if row.get("settleCcy") != SETTLEMENT_CURRENCY:
            raise OkxRuleRefusal(
                f"{inst_id} settles in {row.get('settleCcy')}, not {SETTLEMENT_CURRENCY}"
            )
        if not base_coin or row.get("ctValCcy") != base_coin:
            raise OkxRuleRefusal(
                f"{inst_id} counts its contracts in {row.get('ctValCcy')}, not in its "
                f"base coin {base_coin}"
            )
        if row.get("state") != LIVE:
            raise OkxRuleRefusal(f"{inst_id} is {row.get('state')}, not live; it cannot be traded")
        return cls(
            inst_id=inst_id,
            ct_val=_decimal(row, "ctVal"),
            lot_size=_decimal(row, "lotSz"),
            min_size=_decimal(row, "minSz"),
            tick_size=_decimal(row, "tickSz"),
            max_market_size=_decimal(row, "maxMktSz"),
            state=LIVE,
        )

    def contracts_for(self, base: Decimal) -> Decimal:
        """``base / ctVal`` floored to whole lots.

        Always DOWN, for the reason every venue adapter here repeats: rounding
        up spends capital the allocation engine never granted. A close sized
        from the ledger is whole contracts already, because its opening was.
        """
        raw = base / self.ct_val
        if self.lot_size <= 0:
            return raw
        return (raw / self.lot_size).to_integral_value(rounding=ROUND_DOWN) * self.lot_size

    def base_for(self, contracts: Decimal) -> Decimal:
        """The base-coin size ``contracts`` stand for."""
        return contracts * self.ct_val

    def assert_tradable(self, contracts: Decimal) -> None:
        """Whether one market order of ``contracts`` is placeable.

        Named individually because the remedy differs: below the floor needs a
        bigger grant, above the cap needs a smaller one or less leverage.
        """
        if contracts < self.min_size:
            raise OkxRuleRefusal(
                f"{self.inst_id} requires an order of at least {self.min_size} contracts; "
                f"this one is {contracts}"
            )
        if contracts > self.max_market_size:
            raise OkxRuleRefusal(
                f"{self.inst_id} caps a market order at {self.max_market_size} contracts; "
                f"this one is {contracts}"
            )


def _decimal(row: Mapping[str, Any], field: str) -> Decimal:
    value = row.get(field)
    try:
        if not isinstance(value, str) or not value.strip():
            raise InvalidOperation
        number = Decimal(value)
        if not number.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise OkxApiError(
            f"public/instruments returned an unreadable {field} for {row.get('instId')}"
        ) from None
    return number
