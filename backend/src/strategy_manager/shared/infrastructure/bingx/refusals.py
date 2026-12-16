"""Which BingX failures decide an order, and which leave its fate unknown (D8).

The execution adapter reads these; this module only classifies, so the facts sit beside the
client that raises them. A definitive refusal lets the caller release the reservation; an
ambiguous one keeps it and the job retries, because the order may exist (the lag
CLAUDE.md describes under Binance).

**Ambiguous**: no answer at all (a timeout, a reset connection: no code and no status), a
5xx, a 408, a 429, and the busy or internal-error codes. **Definitive**: the authentication
codes, a client id reused with other parameters (``101400``, BX.5) and every other business
code. The status is read first, as on OKX, because a venue can wrap a server error in a code
that looks like a refusal.

**Not verified live** (BX.7): the busy codes, and the answer to a reduce-only close of a
flat position. Until the latter is seen, no code is read as "already flat".
"""

from typing import Final

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal

# BingX's code for a lookup that found nothing (BX.1, BX.5). It is a miss, not a fact about
# the order: settle's lag rule applies (an attempt with an order id is never released on it).
ORDER_NOT_FOUND_CODE: Final = "109421"
# A client order id reused with other parameters, refused before anything executed (BX.5).
DUPLICATE_CLIENT_ID_CODE: Final = "101400"
# Bad signature, missing permission, wrong key, source IP outside the key's list (BX.1).
AUTH_CODES: Final = frozenset({"100001", "100004", "100413", "100419"})
# The internal-error and busy codes. BingX lists others as busy; none beyond these two is
# confirmed, so they join here when BX.7 or a live run sees them.
AMBIGUOUS_CODES: Final = frozenset({"100500", "109500"})
# Statuses that mean the venue answered, but not with a decision about this order.
AMBIGUOUS_STATUSES: Final = frozenset({408, 429})


def is_definitive_refusal(error: BingxApiError) -> bool:
    """Did BingX decide about this request, or do we simply not know?"""
    if isinstance(error, BingxRuleRefusal):
        return True
    status = error.http_status
    if status is not None and (status >= 500 or status in AMBIGUOUS_STATUSES):
        return False
    if error.code is not None:
        return error.code not in AMBIGUOUS_CODES
    return status is not None and 400 <= status < 500
