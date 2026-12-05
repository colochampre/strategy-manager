"""A user's deposit address, derived from an extended public key (paid-plans PP.5b, S7, D16,
D19, D21).

The server holds one ``xpub`` per network, the BIP44 account of its wallet (``m/44'/195'/0'``
for TRON, ``m/44'/60'/0'`` for BNB Chain). A user's address is the key at ``0/index`` below
it: BIP32 public child derivation, which needs only public data and so holds nothing that can
move what arrives. Only the non-hardened steps exist here.

* TRON: Base58Check of ``0x41`` and the last 20 bytes of the Keccak-256 of the 64-byte
  uncompressed public key.
* BNB Chain: ``0x`` and the same 20 bytes, in EIP-55 mixed case.

Keccak-256 comes from ``pycryptodome``: the standard library's SHA3-256 pads differently and
gives other addresses (D19).
"""

import hashlib
import hmac
from dataclasses import dataclass
from enum import StrEnum

from Crypto.Hash import RIPEMD160, keccak

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.base58 import Base58Error, decode_check, encode_check

#: The version bytes of a mainnet extended public key, ``xpub``.
XPUB_VERSION = bytes.fromhex("0488B21E")
#: The first index that is hardened, which a public key cannot derive.
HARDENED = 2**31
#: The external chain of BIP44, below the account.
EXTERNAL_CHAIN = 0
_TRON_PREFIX = b"\x41"


class Network(StrEnum):
    TRON = "TRON"
    BSC = "BSC"


class InvalidExtendedKeyError(ValueError):
    """The text is not a usable extended public key, or the index cannot be derived."""


@dataclass(frozen=True, slots=True)
class AssignedAddress:
    """The address given to a user on a network, and the index it was derived at."""

    network: Network
    address: str
    index: int


@dataclass(frozen=True, slots=True)
class ExtendedPublicKey:
    depth: int
    parent_fingerprint: bytes
    child_number: int
    chain_code: bytes
    key: bytes  #: the 33-byte compressed public key


def hash160(data: bytes) -> bytes:
    return RIPEMD160.new(hashlib.sha256(data).digest()).digest()


def keccak256(data: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=data).digest()


def parse_xpub(text: str) -> ExtendedPublicKey:
    try:
        payload = decode_check(text)
    except Base58Error as error:
        raise InvalidExtendedKeyError(str(error)) from None
    if len(payload) != 78:
        raise InvalidExtendedKeyError("an extended key is 78 bytes")
    if payload[:4] != XPUB_VERSION:
        raise InvalidExtendedKeyError("not a mainnet extended public key")
    key = payload[45:]
    try:
        secp256k1.decompress(key)
    except secp256k1.InvalidPointError as error:
        raise InvalidExtendedKeyError(str(error)) from None
    return ExtendedPublicKey(
        depth=payload[4],
        parent_fingerprint=payload[5:9],
        child_number=int.from_bytes(payload[9:13], "big"),
        chain_code=payload[13:45],
        key=key,
    )


def serialize_xpub(extended: ExtendedPublicKey) -> str:
    return encode_check(
        XPUB_VERSION
        + bytes([extended.depth])
        + extended.parent_fingerprint
        + extended.child_number.to_bytes(4, "big")
        + extended.chain_code
        + extended.key
    )


def derive_child(parent: ExtendedPublicKey, index: int) -> ExtendedPublicKey:
    """BIP32's ``CKDpub``. A hardened index is refused, and so is the (practically
    impossible) index whose result is not a valid key: BIP32 says to go on to the next."""
    if not 0 <= index < HARDENED:
        raise InvalidExtendedKeyError("only non-hardened indexes derive from a public key")
    if parent.depth >= 255:
        raise InvalidExtendedKeyError("the key is already at the deepest level")
    digest = hmac.new(
        parent.chain_code, parent.key + index.to_bytes(4, "big"), hashlib.sha512
    ).digest()
    left = int.from_bytes(digest[:32], "big")
    if left >= secp256k1.N:
        raise InvalidExtendedKeyError("this index does not give a valid key")
    point = secp256k1.add(secp256k1.multiply(secp256k1.G, left), secp256k1.decompress(parent.key))
    if point is None:
        raise InvalidExtendedKeyError("this index does not give a valid key")
    return ExtendedPublicKey(
        depth=parent.depth + 1,
        parent_fingerprint=hash160(parent.key)[:4],
        child_number=index,
        chain_code=digest[32:],
        key=secp256k1.compress(point),
    )


def derive_child_xpub(xpub: str, index: int) -> str:
    return serialize_xpub(derive_child(parse_xpub(xpub), index))


def _address_bytes(key: bytes) -> bytes:
    """The last 20 bytes of the Keccak-256 of the uncompressed key, without its prefix."""
    return keccak256(secp256k1.uncompressed(secp256k1.decompress(key)))[-20:]


def tron_address(key: bytes) -> str:
    return encode_check(_TRON_PREFIX + _address_bytes(key))


def bsc_address(key: bytes) -> str:
    """The address in EIP-55 mixed case: a hex letter is upper case when the matching nibble
    of the Keccak-256 of the lower-case address is 8 or more."""
    lower = _address_bytes(key).hex()
    digest = keccak256(lower.encode("ascii")).hex()
    return "0x" + "".join(
        char.upper() if char.isalpha() and int(digest[position], 16) >= 8 else char
        for position, char in enumerate(lower)
    )


def deposit_address(xpub: str, network: Network, index: int) -> str:
    """The address of the key at ``0/index`` below ``xpub``, on ``network``."""
    account = parse_xpub(xpub)
    leaf = derive_child(derive_child(account, EXTERNAL_CHAIN), index)
    return tron_address(leaf.key) if network is Network.TRON else bsc_address(leaf.key)
