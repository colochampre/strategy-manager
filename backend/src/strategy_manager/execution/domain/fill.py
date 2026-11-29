"""``Fill``: what ``ExchangePort.submit`` returns on a successful order
(design.md § execution/ and ledger/ (slice 5); spec: trade-execution § Fill
Recording).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from strategy_manager.shared.domain.errors import InvariantViolation

# Every fill the DRY_RUN fake exchange mints carries this prefix on its
# ``exchange_fill_id``. It is the single definition: the fake mints with it and
# performance reads exclude on it, so a rehearsal fill can never reach a
# figure (design.md § 12). Safe as a marker because Bybit ``execId`` values are
# UUIDs and Binance trade ids are integers -- no live fill can start with it.
# The value is a data contract, too: ledger rows already written carry it.
REHEARSAL_FILL_ID_PREFIX = "fake-fill-"

# The ``exchange_fill_id`` (and ``exchange_order_id``) of a ledger row the system booked
# ITSELF for a position the venue closed outside it, at an estimated price (manual-trading
# MT.5a). The rest of the id says where the price came from (``reconciled-candle-<id>`` or
# ``reconciled-mark-<id>``). Unlike a rehearsal fill it is a LIVE one: it counts for "touched",
# for the opposite-position read and for PnL, and the read models tell it apart by this
# prefix (``estimated_price``). Safe as a marker for the reason above: no venue id starts
# with it. A data contract too: ledger rows already written carry it.
RECONCILED_FILL_ID_PREFIX = "reconciled-"

# The same contract for an ORDER: the fake exchange mints every
# ``exchange_order_id`` with this prefix. It is what tells a rehearsal order
# still waiting for ``execution.settle`` from a live one BEFORE any fill exists
# (the mode guard, decision 28). Bybit's ``orderId`` is a UUID and Binance's an
# integer, so no live order can start with it.
REHEARSAL_ORDER_ID_PREFIX = "fake-order-"


@dataclass(frozen=True, slots=True)
class Fill:
    """Exchange-reported fill details. ``price`` here is the real fill
    price — never the alert's bar-close reference price used to size the
    order.

    That holds of a LIVE fill. A rehearsal fill (``fake-fill-`` prefix) is
    minted by the simulated exchange and, since decision 45, IS priced at the
    price its alert carried; the prefix, not the price, is what marks it."""

    exchange_order_id: str
    exchange_fill_id: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    fee_currency: str
    filled_at: datetime


def average_fill_price(fills: Sequence[Fill]) -> Decimal:
    """The volume-weighted average price of ``fills``: what the position cost per unit.

    The protective stop of a Binance opening lies a percentage away from this, so it is the
    quantity-weighted mean, never the first fill's price and never the plain mean. Fills of
    no quantity have no price to average and are refused rather than read as zero."""
    quantity = sum((fill.quantity for fill in fills), Decimal(0))
    if quantity <= 0:
        raise InvariantViolation("no fill quantity to average a price over")
    return sum((fill.quantity * fill.price for fill in fills), Decimal(0)) / quantity
