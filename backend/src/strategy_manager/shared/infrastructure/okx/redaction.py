"""Masks what OKX echoes back that must never be kept.

Some OKX error messages repeat the API key (a UUID) and the caller's IP address
verbatim; ``50110`` names the IP, and a refused key is named in others (probe
OKX.1). Every message that leaves the transport goes through ``redact`` first,
so neither reaches a log line, an exception or an alert.
"""

import re
from typing import Final

_UUID: Final = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_IPV4: Final = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# Two to seven colons between hex groups. Loose on purpose (it also masks a clock
# time such as 12:00:00), since masking too much in an error message costs nothing.
_IPV6: Final = re.compile(
    r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Za-z:])"
)

MASK: Final = "***"


def redact(text: str) -> str:
    """``text`` with every UUID, IPv4 and IPv6 address replaced by ``***``."""
    masked = _UUID.sub(MASK, text)
    masked = _IPV6.sub(MASK, masked)
    return _IPV4.sub(MASK, masked)
