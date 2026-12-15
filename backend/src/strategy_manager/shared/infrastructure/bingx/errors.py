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
