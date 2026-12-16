"""BingX request signing (probe BX.1): every param plus ``timestamp`` in ms,
sorted by key, joined raw as ``k=v&...``, signed with lowercase hex
HMAC-SHA256, the signature appended as ``signature`` and the key sent in
``X-BX-APIKEY``. Rule 1: the key and secret below are made up."""

import hmac
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.bingx.signer import (
    KEY_HEADER,
    BingxCredentials,
    BingxSigner,
)

API_KEY = "FAKE-BINGX-KEY-abcd"
API_SECRET = "FAKE-BINGX-SECRET"


class FrozenClock:
    def now(self) -> datetime:
        return datetime(2025, 12, 15, 12, 0, 0, 123456, tzinfo=UTC)


def _signer() -> BingxSigner:
    return BingxSigner(BingxCredentials(api_key=API_KEY, api_secret=API_SECRET), FrozenClock())


def test_the_params_and_the_timestamp_are_sorted_and_signed_in_lowercase_hex() -> None:
    """The expected signature was computed once, outside this code, over the
    exact string in the assertion."""
    signed = _signer().sign({"symbol": "SOL-USDT", "recvWindow": "5000"})

    assert signed.query == (
        "recvWindow=5000&symbol=SOL-USDT&timestamp=1765800000123"
        "&signature=626d187bd8c7555a96152e83d7fd4967c13098f2dd1af32258d781c6c62f215e"
    )
    assert dict(signed.headers) == {KEY_HEADER: API_KEY}
    assert KEY_HEADER == "X-BX-APIKEY"


def test_a_json_value_is_signed_raw_and_sent_with_its_values_url_encoded() -> None:
    """BingX's authentication reference: the signature is computed over the raw string, and
    when that string holds ``[`` or ``{`` every VALUE (never a key) travels URL-encoded, as
    ``encodeURIComponent`` encodes it, a space as ``%20``. The expected values are written out
    by hand; only the HMAC is computed here, over the raw string."""
    stop = '{"type":"STOP_MARKET", "stopPrice":180.5}'
    signed = _signer().sign({"symbol": "SOL-USDT", "stopLoss": stop, "note": "a(b)!~*'"})

    raw = f"note=a(b)!~*'&stopLoss={stop}&symbol=SOL-USDT&timestamp=1765800000123"
    signature = hmac.new(API_SECRET.encode(), raw.encode(), sha256).hexdigest()
    assert signed.query == (
        "note=a(b)!~*'"
        "&stopLoss=%7B%22type%22%3A%22STOP_MARKET%22%2C%20%22stopPrice%22%3A180.5%7D"
        f"&symbol=SOL-USDT&timestamp=1765800000123&signature={signature}"
    )


def test_no_params_still_signs_the_timestamp() -> None:
    signed = _signer().sign()

    assert signed.query.startswith("timestamp=1765800000123&signature=")
    signature = signed.query.split("&signature=")[1]
    assert len(signature) == 64
    assert signature == signature.lower()


@pytest.mark.parametrize("name", ["timestamp", "signature"])
def test_a_caller_cannot_supply_the_timestamp_or_the_signature(name: str) -> None:
    with pytest.raises(InvariantViolation, match=name):
        _signer().sign({name: "1"})


@pytest.mark.parametrize("field", ["api_key", "api_secret"])
def test_credentials_refuse_an_empty_value(field: str) -> None:
    values = {"api_key": API_KEY, "api_secret": API_SECRET, field: ""}
    with pytest.raises(InvariantViolation, match=field):
        BingxCredentials(**values)


def test_credentials_show_at_most_the_last_four_of_the_key() -> None:
    shown = repr(BingxCredentials(api_key=API_KEY, api_secret=API_SECRET))

    assert API_SECRET not in shown
    assert API_KEY not in shown
    assert "abcd" in shown
