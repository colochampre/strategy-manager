"""Errors raised by the BingX adapters.

Infrastructure failures, not domain errors, mirroring ``okx/errors.py``.
"""


class BingxError(Exception):
    """Base class for every BingX adapter failure."""


class BingxApiError(BingxError):
    """BingX was reachable but did not return a usable result, or was not reached.

    ``code`` carries BingX's own ``code`` when the answer had one, as a string;
    ``http_status`` the status when it was not 200. The message is always
    redacted (``redaction.redact``).
    """

    def __init__(
        self, message: str, *, code: str | None = None, http_status: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class BingxRuleRefusal(BingxApiError):
    """A contract rule the venue's own catalogue enforces, checked before any order is
    sent: a symbol that takes no new positions or no openings over the API, one settled in
    another currency, or a size under the quantity or notional minimum
    (``BingxContract``).

    Kept distinct from a plain ``BingxApiError`` so the adapter can translate EXACTLY this,
    as it does OKX's ``OkxRuleRefusal``, without also catching a read that failed for an
    unrelated reason.
    """
