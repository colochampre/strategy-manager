"""Which perpetuals OKX lists, read WITHOUT a key.

The API process uses this to validate the pairs a strategy may trade. It builds
on :class:`OkxPublicTransport`, which cannot sign, so this module has no
credential to leak (rule 8).

**One filter, shared with the order path.** Every row of
``GET /api/v5/public/instruments?instType=SWAP`` goes through
``OkxInstrument.from_wire``, so "available" means "the order path could build
this instrument and would not refuse it": linear, USDT-settled, live, and
counted in its own base coin. The listing also holds inverse and USDC-margined
swaps; they are refused by that same code and are not an anomaly.

**The spelling is the other sources'.** ``STX-USDT-SWAP`` is answered as
``STXUSDT``, the bare form Bybit and Binance list and ``market_key`` produces,
so a strategy's ``STXUSDT.P`` matches. The inverse of
``okx_futures_exchange.venue_symbol``, which the order path uses.

**What fails here without a log line?** Nothing is dropped quietly: a row that
cannot be read (a size that is not a number) is skipped with ONE warning per
read; a non-empty listing that leaves no served pair is unreadable, not empty,
so it raises and logs one error naming the contract types and states that
arrived. Not verified live: the listing is one page, with no cursor.
"""

import logging
import time
from collections import Counter
from collections.abc import Callable
from typing import Any, Final

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.instrument import (
    SETTLEMENT_CURRENCY,
    OkxInstrument,
)
from strategy_manager.shared.infrastructure.okx.transport import OkxPublicTransport

logger = logging.getLogger(__name__)

INSTRUMENTS_PATH: Final = "/api/v5/public/instruments"
SWAP: Final = "SWAP"
_SYMBOLS_NAMED: Final = 10


class OkxPublicCatalogue:
    """Reads the ``SWAP`` listing and filters it for one pool."""

    def __init__(
        self,
        transport: OkxPublicTransport,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._monotonic = monotonic

    async def tradable_perpetuals(self, settlement_currency: str) -> tuple[str, ...]:
        """Bare symbols of every served perpetual, in the order OKX listed them.

        Only USDT is served (one OKX pool, rule 5): another currency has no pairs.
        Raises ``OkxApiError`` when the venue cannot be read or a non-empty
        listing yields no served pair.
        """
        started = self._monotonic()
        rows = await self._transport.get(INSTRUMENTS_PATH, {"instType": SWAP})

        served: list[str] = []
        skipped: list[str] = []
        refused: Counter[str] = Counter()
        for row in rows:
            try:
                instrument = OkxInstrument.from_wire(row)
            except OkxRuleRefusal:
                refused[_shape_of(row)] += 1
                continue
            except (OkxApiError, AttributeError):
                skipped.append(_inst_id_of(row))
                continue
            base = instrument.inst_id.split("-")[0]
            served.append(f"{base}{SETTLEMENT_CURRENCY}")

        if skipped:
            logger.warning(
                "okx swap catalogue: skipped %d malformed entries, treated as not "
                "available (instruments: %s)",
                len(skipped),
                ", ".join(skipped[:_SYMBOLS_NAMED]),
            )

        available = tuple(served) if settlement_currency == SETTLEMENT_CURRENCY else ()

        if rows and not served:
            logger.error(
                "okx swap catalogue: %d entries listed but none is a served perpetual; "
                "the filter may no longer match the venue. shapes refused: %s; "
                "skipped: %d",
                len(rows),
                dict(refused),
                len(skipped),
            )
            raise OkxApiError(
                f"the {SWAP} catalogue lists {len(rows)} entries but no served perpetual"
            )

        logger.info(
            "okx swap catalogue read: settlement_currency=%s listed=%d available=%d "
            "skipped=%d elapsed_ms=%d",
            settlement_currency,
            len(rows),
            len(available),
            len(skipped),
            round((self._monotonic() - started) * 1000),
        )
        return available


def _inst_id_of(row: Any) -> str:
    if isinstance(row, dict) and isinstance(row.get("instId"), str):
        return str(row["instId"])
    return "<no instId>"


def _shape_of(row: Any) -> str:
    """``ctType/settleCcy/state`` of a refused row, for the one error line."""
    if not isinstance(row, dict):
        return "<not an object>"
    return f"{row.get('ctType')}/{row.get('settleCcy')}/{row.get('state')}"
