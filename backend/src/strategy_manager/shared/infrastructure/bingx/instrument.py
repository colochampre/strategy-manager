"""One BingX perpetual's trading rules, and the contract arithmetic.

**BingX sizes in the BASE coin, with no contract multiplier** (probe BX.1), so unlike OKX
nothing converts: the quantity is floored to ``10^-quantityPrecision`` and checked against
``tradeMinQuantity`` and ``tradeMinUSDT`` (D1). The catalogue's ``size`` is NOT the step (SOL
and STX report ``1`` and trade in hundredths and whole coins), and nothing here reads it.

**Which symbols may be opened.** ``status`` 25 takes no new positions and
``apiStateOpen`` ``false`` takes no openings over the API (BX.1: 12 and 146 of 1,369), and a
USDC-settled contract would sit outside the one USDT pool. All three refuse an OPENING only:
a close must stay possible on a symbol that stopped accepting new positions, so the flags
are checked by ``assert_can_open`` and never by the reading or the arithmetic.

**A stop price is text.** ``format_price`` quantizes the ``Decimal`` at ``pricePrecision``
and prints it; it never passes through a float (BX.5's verifier advisory), which would lose
digits on a price with many of them.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Final

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal

SETTLEMENT_CURRENCY: Final = "USDT"
# ``status`` 1 trades; 25 takes no new positions (BX.1).
TRADING_STATUS: Final = "1"
CONTRACTS_PATH: Final = "/openApi/swap/v2/quote/contracts"


@dataclass(frozen=True, slots=True)
class BingxContract:
    """A catalogue row, reduced to the fields the rules need.

    ``status`` is kept as the venue's own text (BingX sends a number); ``min_notional`` is
    ``tradeMinUSDT``, the smallest order value in the settlement currency.
    """

    symbol: str
    currency: str
    status: str
    api_state_open: bool
    quantity_precision: int
    price_precision: int
    min_quantity: Decimal
    min_notional: Decimal

    @classmethod
    def from_wire(cls, row: Mapping[str, Any]) -> "BingxContract":
        """Reads the row; a field that cannot be read is an error, never a default.

        It does not refuse a symbol that cannot be opened: that one must still be read to
        close a position on it. ``assert_can_open`` refuses.
        """
        symbol = _text(row, "symbol")
        return cls(
            symbol=symbol,
            currency=_text(row, "currency"),
            status=_text(row, "status"),
            api_state_open=_flag(row, "apiStateOpen"),
            quantity_precision=_precision(row, "quantityPrecision"),
            price_precision=_precision(row, "pricePrecision"),
            min_quantity=_decimal(row, "tradeMinQuantity"),
            min_notional=_decimal(row, "tradeMinUSDT"),
        )

    def floor_quantity(self, quantity: Decimal) -> Decimal:
        """``quantity`` floored to ``10^-quantityPrecision`` (D1).

        Always DOWN, as every venue adapter here: rounding up spends capital the
        allocation engine never granted. A close sized from the ledger is on the step
        already, because its opening was.
        """
        return quantity.quantize(Decimal(1).scaleb(-self.quantity_precision), rounding=ROUND_DOWN)

    def assert_can_open(self) -> None:
        """Whether this symbol takes a new position over the API, named per reason because
        the remedy differs: a status 25 symbol needs to wait, an API-closed one cannot be
        traded here at all, and a USDC one needs another pool (D8, D10)."""
        if self.currency != SETTLEMENT_CURRENCY:
            raise BingxRuleRefusal(
                f"{self.symbol} settles in {self.currency}, not {SETTLEMENT_CURRENCY}"
            )
        if self.status != TRADING_STATUS:
            raise BingxRuleRefusal(
                f"{self.symbol} is in status {self.status}, not {TRADING_STATUS}; "
                "it takes no new positions"
            )
        if not self.api_state_open:
            raise BingxRuleRefusal(f"{self.symbol} does not accept openings over the API")

    def assert_tradable(self, quantity: Decimal, price: Decimal) -> None:
        """Whether an order of ``quantity`` at ``price`` meets both minimums (D1).

        Named individually because the remedy differs: both need a bigger grant, but the
        message says which floor was missed. A zero quantity never passes, whatever the
        row's minimums say.
        """
        if quantity <= 0 or quantity < self.min_quantity:
            raise BingxRuleRefusal(
                f"{self.symbol} requires an order of at least {self.min_quantity}; "
                f"this one is {quantity}"
            )
        notional = quantity * price
        if notional < self.min_notional:
            raise BingxRuleRefusal(
                f"{self.symbol} requires a notional of at least {self.min_notional} "
                f"{self.currency}; this one is {notional}"
            )

    def format_price(self, price: Decimal) -> str:
        """``price`` as plain decimal text at ``pricePrecision`` (D3).

        Half-up, the usual reading of a price step. A price that rounds to zero or less is
        refused: a stop at nothing would fire at once.
        """
        step = Decimal(1).scaleb(-self.price_precision)
        rounded = price.quantize(step, rounding=ROUND_HALF_UP)
        if rounded <= 0:
            raise BingxRuleRefusal(
                f"{self.symbol} stop price {price} is not positive at {self.price_precision} "
                "decimals"
            )
        return format(rounded, "f")


def _unreadable(row: Mapping[str, Any], field: str) -> BingxApiError:
    return BingxApiError(f"{CONTRACTS_PATH} returned an unreadable {field} for {row.get('symbol')}")


def _text(row: Mapping[str, Any], field: str) -> str:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
        raise _unreadable(row, field)
    return str(value).strip()


def _flag(row: Mapping[str, Any], field: str) -> bool:
    """``apiStateOpen`` arrives as the TEXT ``"true"`` or ``"false"`` (BX.1)."""
    text = str(row.get(field)).strip().lower()
    if text not in ("true", "false"):
        raise _unreadable(row, field)
    return text == "true"


def _precision(row: Mapping[str, Any], field: str) -> int:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise _unreadable(row, field)
    try:
        number = int(value)
    except ValueError:
        raise _unreadable(row, field) from None
    if number < 0:
        raise _unreadable(row, field)
    return number


def _decimal(row: Mapping[str, Any], field: str) -> Decimal:
    """A figure BingX sends as text, or as a JSON number. A JSON number is re-read through
    its shortest text (``str``), which is the digits BingX wrote, never a binary value."""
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
        raise _unreadable(row, field) from None
    return number
