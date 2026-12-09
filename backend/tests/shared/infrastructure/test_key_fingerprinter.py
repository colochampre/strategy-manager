"""``KeyFingerprinter`` -- the keyed hash of an API key (account-uniqueness D2).

The fingerprint is what makes "the same key" comparable without storing the key:
deterministic under one secret, different under another (so it reveals nothing
without the server's secret), and never the key itself. The secret is validated
like the master key: 32 bytes of base64, else ``InvariantViolation``.
"""

import base64
import hashlib
import hmac
import os

import pytest

from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.crypto import (
    MASTER_KEY_BYTES,
    KeyFingerprinter,
)

API_KEY = "FINGERPRINT-FAKE-KEY-abcd"
OTHER_KEY = "FINGERPRINT-FAKE-KEY-efgh"


def _encoded(secret: bytes) -> str:
    return base64.b64encode(secret).decode()


def test_the_fingerprint_is_the_lowercase_hex_hmac_sha256_of_the_key() -> None:
    secret = os.urandom(MASTER_KEY_BYTES)

    fingerprint = KeyFingerprinter.from_base64(_encoded(secret)).fingerprint(API_KEY)

    assert fingerprint == hmac.new(secret, API_KEY.encode("utf-8"), hashlib.sha256).hexdigest()
    assert fingerprint == fingerprint.lower()
    assert len(fingerprint) == 64


def test_one_key_under_one_secret_always_gives_the_same_fingerprint() -> None:
    fingerprinter = KeyFingerprinter(os.urandom(MASTER_KEY_BYTES))

    assert fingerprinter.fingerprint(API_KEY) == fingerprinter.fingerprint(API_KEY)
    assert fingerprinter.fingerprint(API_KEY) != fingerprinter.fingerprint(OTHER_KEY)


def test_the_same_key_under_another_secret_gives_another_fingerprint() -> None:
    first = KeyFingerprinter(os.urandom(MASTER_KEY_BYTES))
    second = KeyFingerprinter(os.urandom(MASTER_KEY_BYTES))

    assert first.fingerprint(API_KEY) != second.fingerprint(API_KEY)


def test_the_fingerprint_does_not_contain_the_key() -> None:
    fingerprint = KeyFingerprinter(os.urandom(MASTER_KEY_BYTES)).fingerprint(API_KEY)

    assert API_KEY not in fingerprint
    assert API_KEY.encode().hex() not in fingerprint


def test_a_secret_of_the_wrong_length_is_rejected() -> None:
    with pytest.raises(InvariantViolation, match="32 bytes"):
        KeyFingerprinter(os.urandom(16))


def test_from_base64_rejects_an_empty_secret() -> None:
    with pytest.raises(InvariantViolation, match="not set"):
        KeyFingerprinter.from_base64("")


def test_from_base64_rejects_a_non_base64_secret() -> None:
    with pytest.raises(InvariantViolation, match="base64"):
        KeyFingerprinter.from_base64("this is not base64!!!")


def test_from_base64_rejects_a_base64_secret_of_the_wrong_length() -> None:
    with pytest.raises(InvariantViolation, match="32 bytes"):
        KeyFingerprinter.from_base64(_encoded(os.urandom(31)))


def test_an_error_message_never_carries_the_secret() -> None:
    bad = _encoded(os.urandom(31))

    with pytest.raises(InvariantViolation) as caught:
        KeyFingerprinter.from_base64(bad)

    assert bad not in str(caught.value)
