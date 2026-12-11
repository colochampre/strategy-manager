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
    """

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
