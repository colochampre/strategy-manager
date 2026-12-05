"""Base58Check, the text form of an extended key and of a TRON address (paid-plans PP.5b)."""

import hashlib

_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {char: position for position, char in enumerate(_ALPHABET)}


class Base58Error(ValueError):
    """Not Base58Check text: a foreign character or a checksum that does not match."""


def _checksum(payload: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]


def encode_check(payload: bytes) -> str:
    data = payload + _checksum(payload)
    number = int.from_bytes(data, "big")
    digits = ""
    while number:
        number, remainder = divmod(number, 58)
        digits = _ALPHABET[remainder] + digits
    leading_zeros = len(data) - len(data.lstrip(b"\x00"))
    return "1" * leading_zeros + digits


def decode_check(text: str) -> bytes:
    """The payload of Base58Check text, its checksum verified."""
    number = 0
    for char in text:
        if char not in _INDEX:
            raise Base58Error("not Base58 text")
        number = number * 58 + _INDEX[char]
    body = number.to_bytes((number.bit_length() + 7) // 8, "big")
    data = b"\x00" * (len(text) - len(text.lstrip("1"))) + body
    if len(data) < 5:
        raise Base58Error("too short")
    payload, checksum = data[:-4], data[-4:]
    if _checksum(payload) != checksum:
        raise Base58Error("the checksum does not match")
    return payload
