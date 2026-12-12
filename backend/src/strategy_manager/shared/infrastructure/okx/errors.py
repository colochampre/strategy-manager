"""Errors raised by the OKX adapters.

Infrastructure failures, not domain errors, mirroring ``bybit/errors.py``.
"""


class OkxError(Exception):
    """Base class for every OKX adapter failure."""


class OkxApiError(OkxError):
    """OKX was reachable but did not return a usable result, or was not reached.

    ``code`` carries OKX's own ``code`` when the answer had one; ``http_status``
    the status when it was not 200. The message is always redacted
    (``redaction.redact``): OKX echoes the API key and the caller's IP in some
    of its messages.

    ``item_code`` and ``item_message`` carry the reason OKX gives PER ITEM
    (``data[].sCode`` / ``sMsg``) when a write is refused: the order endpoints
    answer ``code`` ``1`` or ``2`` with an empty ``msg`` and the real reason
    only on the row (``50123``, ``51008``...). Without them every refusal reads
    the same. The message is redacted like the top-level one.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        http_status: int | None = None,
        item_code: str | None = None,
        item_message: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.item_code = item_code
        self.item_message = item_message


class OkxRuleRefusal(OkxApiError):
    """An instrument rule the venue's own catalogue enforces, checked before any
    order is sent: not a linear USDT perpetual of the base coin, not live, or a
    size outside ``minSz`` and ``maxMktSz`` (``OkxInstrument``).

    Kept distinct from a plain ``OkxApiError`` so the futures adapter can
    translate EXACTLY this, as it does Bybit's ``BybitRuleRefusal``, without
    also catching a read that failed for an unrelated reason.
    """
