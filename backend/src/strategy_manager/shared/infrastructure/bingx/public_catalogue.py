"""Which perpetuals BingX lists, read WITHOUT a key (D10).

The API process uses this to validate the pairs a strategy may trade. It builds on
:class:`BingxPublicTransport`, which cannot sign, so this module has no credential to leak
(rule 8).

**One filter, shared with the order path.** Every row of
``GET /openApi/swap/v2/quote/contracts`` goes through ``BingxContract.from_wire`` and
``assert_can_open``, so "available" means "the adapter would open it": USDT-settled, status
1 and open to the API. The listing also holds USDC-settled contracts (49 of 1,369 in BX.1);
they are refused by that same code and are not an anomaly.

**The spelling is the other sources'.** ``SOL-USDT`` is answered as ``SOLUSDT``, the bare
form Bybit, Binance and OKX list and ``market_key`` produces, so a strategy's ``SOLUSDT.P``
matches. The inverse of ``bingx_futures_exchange.venue_symbol``, which the order path uses.

**What fails here without a log line?** Nothing is dropped quietly: a row that cannot be
read is skipped with ONE warning per read; a non-empty listing that leaves no served pair is
unreadable, not empty, so it raises and logs one error naming the shapes that arrived. The
listing is one answer, with no page (BX.1 read all 1,369 rows in one).
"""

import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, Final

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal
from strategy_manager.shared.infrastructure.bingx.instrument import (
    CONTRACTS_PATH,
    SETTLEMENT_CURRENCY,
    BingxContract,
)
from strategy_manager.shared.infrastructure.bingx.transport import BingxPublicTransport

logger = logging.getLogger(__name__)

_SYMBOLS_NAMED: Final = 10


class BingxPublicCatalogue:
    """Reads the perpetual listing and filters it for one pool."""

    def __init__(
        self,
        transport: BingxPublicTransport,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._monotonic = monotonic

    async def tradable_perpetuals(self, settlement_currency: str) -> tuple[str, ...]:
        """Bare symbols of every served perpetual, in the order BingX listed them.

        Only USDT is served (one BingX pool): another currency has no pairs. Raises
        ``BingxApiError`` when the venue cannot be read or a non-empty listing yields no
        served pair.
        """
        started = self._monotonic()
        rows = await self._transport.get(CONTRACTS_PATH)
        if not isinstance(rows, list):
            raise BingxApiError(f"GET {CONTRACTS_PATH} returned no list")

        served: list[str] = []
        skipped: list[str] = []
        refused: Counter[str] = Counter()
        for row in rows:
            if not isinstance(row, dict):
                skipped.append("<not an object>")
                continue
            try:
                contract = BingxContract.from_wire(row)
                contract.assert_can_open()
                base = _base_of(contract.symbol)
            except BingxRuleRefusal:
                refused[_shape_of(row)] += 1
                continue
            except BingxApiError:
                skipped.append(_symbol_of(row))
                continue
            served.append(f"{base}{SETTLEMENT_CURRENCY}")

        if skipped:
            logger.warning(
                "bingx perpetual catalogue: skipped %d malformed entries, treated as not "
                "available (symbols: %s)",
                len(skipped),
                ", ".join(skipped[:_SYMBOLS_NAMED]),
            )

        if rows and not served:
            logger.error(
                "bingx perpetual catalogue: %d entries listed but none is a served perpetual; "
                "the filter may no longer match the venue. shapes refused: %s; skipped: %d",
                len(rows),
                dict(refused),
                len(skipped),
            )
            raise BingxApiError(
                f"the perpetual catalogue lists {len(rows)} entries but no served perpetual"
            )

        available = tuple(served) if settlement_currency == SETTLEMENT_CURRENCY else ()
        logger.info(
            "bingx perpetual catalogue read: settlement_currency=%s listed=%d available=%d "
            "skipped=%d elapsed_ms=%d",
            settlement_currency,
            len(rows),
            len(available),
            len(skipped),
            round((self._monotonic() - started) * 1000),
        )
        return available


def _base_of(symbol: str) -> str:
    """``SOL-USDT`` into ``SOL``. Any other shape is unreadable, never renamed: a guessed base
    would offer a market the order path cannot name."""
    base, separator, quote = symbol.partition("-")
    if not separator or not base or quote != SETTLEMENT_CURRENCY:
        raise BingxApiError(f"BingX listed {symbol!r}, which is not BASE-{SETTLEMENT_CURRENCY}")
    return base


def _symbol_of(row: Mapping[str, Any]) -> str:
    symbol = row.get("symbol")
    return symbol if isinstance(symbol, str) and symbol else "<no symbol>"


def _shape_of(row: Mapping[str, Any]) -> str:
    """``currency/status/apiStateOpen`` of a refused row, for the one error line."""
    return f"{row.get('currency')}/{row.get('status')}/{row.get('apiStateOpen')}"
