"""The pure parts of the read-only BingX probe: how a request is signed, what is
kept out of its output, and how the key's permission codes are read."""

import hashlib
import hmac

from check_bingx_read import permission_names, redact, signed_query

SECRET = "UnitTestSecretNotARealOne0000000000000000000000000000000000000000"
KEY = "UnitTestKeyNotARealOne00000000000000000000000000000000000000000000"


def test_the_query_is_sorted_by_key_and_signed_in_lowercase_hex_last() -> None:
    query = signed_query(
        SECRET, {"symbol": "SOL-USDT", "recvWindow": "5000"}, timestamp_ms=1765800000000
    )

    raw = "recvWindow=5000&symbol=SOL-USDT&timestamp=1765800000000"
    expected = hmac.new(SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
    assert query == f"{raw}&signature={expected}"
    assert expected == expected.lower()


def test_a_query_with_no_params_signs_the_timestamp_alone() -> None:
    query = signed_query(SECRET, {}, timestamp_ms=1)

    expected = hmac.new(SECRET.encode(), b"timestamp=1", hashlib.sha256).hexdigest()
    assert query == f"timestamp=1&signature={expected}"


def test_the_key_the_secret_and_addresses_never_reach_the_output() -> None:
    message = (
        f"key {KEY} secret {SECRET} not allowed from 203.0.113.7 or 2001:db8::1, uid 1234567890123"
    )

    shown = redact(message, KEY, SECRET)

    for leaked in (KEY, SECRET, "203.0.113.7", "2001:db8::1", "1234567890123"):
        assert leaked not in shown, leaked
    assert "not allowed from" in shown


def test_permission_codes_are_named_and_withdraw_is_flagged() -> None:
    assert permission_names([2, 3, 4]) == ["read", "perpetual trade", "universal transfer"]
    assert permission_names([5]) == ["WITHDRAW"]
    assert permission_names([2, 99]) == ["read", "unknown code 99"]
