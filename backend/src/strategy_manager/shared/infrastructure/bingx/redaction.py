"""Masks what a BingX message could carry that must never be kept.

A refusal for an IP outside the key's list can name the caller's address, and a
message can repeat the API key or an account id. Every message that leaves the
transport goes through ``redact`` first, so none of them reaches a log line, an
exception or an alert. Loose on purpose: masking too much in an error message
costs nothing.
"""

import re
from typing import Final

# An API key or secret: a long run of letters and digits.
_TOKEN: Final = re.compile(r"\b[A-Za-z0-9]{24,}\b")
# Two to seven colons between hex groups (it also masks a clock time).
_IPV6: Final = re.compile(
    r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Za-z:])"
)
_IPV4: Final = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# An account id: ``uid`` has 7 digits and ``userId`` 19 (probe BX.1).
_DIGITS: Final = re.compile(r"\d{7,}")

MASK: Final = "***"


def redact(text: str) -> str:
    """``text`` with every long token, IP address and run of 7+ digits replaced
    by ``***``."""
    masked = _TOKEN.sub(MASK, text)
    masked = _IPV6.sub(MASK, masked)
    masked = _IPV4.sub(MASK, masked)
    return _DIGITS.sub(MASK, masked)
