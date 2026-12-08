"""Transaction signing for the owner's home collection script (paid-plans PP.5f, D26).

Everything that touches a private key lives here, under ``scripts/``, and nowhere in the
server: the server holds only public keys. Written in the code, with no dependency beyond the
standard library, the project's secp256k1 module and Keccak-256 (``pycryptodome``, D19):

* ECDSA over secp256k1 with RFC 6979's deterministic nonce (HMAC-SHA256), low-s signatures and
  the recovery id, pinned by the published vectors in ``tests/scripts/test_collection_signing.py``;
* BNB Chain: RLP and a legacy EIP-155 transaction, and the ``transfer(address,uint256)`` call;
* TRON: the protobuf ``Transaction.raw`` of a TRX transfer and of a TRC20 ``transfer``, whose
  id is the SHA-256 of that raw data, and its 65-byte ``r || s || recovery id`` signature.

Every transaction is built from the owner's own inputs and signed here. Nothing a remote
endpoint built is ever signed: the endpoints only answer reads and carry the signed bytes out.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.base58 import Base58Error, decode_check
from strategy_manager.billing.domain.deposit import keccak256

_TRANSFER_SELECTOR = bytes.fromhex("a9059cbb")  # transfer(address,uint256)
_TRON_ADDRESS_LENGTH = 21
_TRON_PREFIX = 0x41
_HEX_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")


class SigningError(ValueError):
    """An input that cannot be signed: a malformed address, a negative amount."""


# --- ECDSA ----------------------------------------------------------------------------------


def _rfc6979_nonces(private_key: int, digest: bytes):  # type: ignore[no-untyped-def]
    """RFC 6979 section 3.2 with HMAC-SHA256 for secp256k1 (``qlen`` = 256): the candidate
    nonces in order, the first of which is used unless it is out of range."""
    x = private_key.to_bytes(32, "big")
    h1 = (int.from_bytes(digest, "big") % secp256k1.N).to_bytes(32, "big")
    v = b"\x01" * 32
    k = b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        candidate = int.from_bytes(v, "big")
        if 1 <= candidate < secp256k1.N:
            yield candidate
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_digest(private_key: int, digest: bytes) -> tuple[int, int, int]:
    """``(r, s, recovery id)`` of a 32-byte digest: ``s`` is the low one, and the recovery id
    (0 or 1) tells which public key the signature names."""
    if not 1 <= private_key < secp256k1.N:
        raise SigningError("not a valid private key")
    if len(digest) != 32:
        raise SigningError("a digest is 32 bytes")
    z = int.from_bytes(digest, "big")
    for k in _rfc6979_nonces(private_key, digest):
        point = secp256k1.multiply(secp256k1.G, k)
        assert point is not None
        r = point[0] % secp256k1.N
        s = pow(k, -1, secp256k1.N) * (z + r * private_key) % secp256k1.N
        if r == 0 or s == 0:
            continue
        recid = (point[1] & 1) | (2 if point[0] >= secp256k1.N else 0)
        if s > secp256k1.N // 2:
            s = secp256k1.N - s
            recid ^= 1
        return r, s, recid
    raise AssertionError("unreachable: the nonces never end")


def recover_public_key(digest: bytes, r: int, s: int, recid: int) -> tuple[int, int]:
    """The public key a signature of ``digest`` names: how the tests prove a signature is the
    signer's, and how a verifier would know it."""
    x = r + (secp256k1.N if recid & 2 else 0)
    if x >= secp256k1.P:
        raise SigningError("not a recoverable signature")
    point = secp256k1.decompress(bytes([2 + (recid & 1)]) + x.to_bytes(32, "big"))
    z = int.from_bytes(digest, "big")
    r_inverse = pow(r, -1, secp256k1.N)
    left = secp256k1.multiply(point, s * r_inverse)
    right = secp256k1.multiply(secp256k1.G, -z * r_inverse)
    found = secp256k1.add(left, right)
    if found is None:
        raise SigningError("not a recoverable signature")
    return found


# --- BNB Chain ------------------------------------------------------------------------------


def rlp_encode(item: "int | bytes | list[object]") -> bytes:
    """RLP of an unsigned integer (big-endian, no leading zeros), a byte string or a list."""
    if isinstance(item, int):
        if item < 0:
            raise SigningError("RLP does not carry a negative integer")
        item = item.to_bytes((item.bit_length() + 7) // 8, "big")
    if isinstance(item, bytes):
        if len(item) == 1 and item[0] < 0x80:
            return item
        return _rlp_prefix(len(item), 0x80) + item
    body = b"".join(rlp_encode(part) for part in item)  # type: ignore[arg-type]
    return _rlp_prefix(len(body), 0xC0) + body


def _rlp_prefix(length: int, offset: int) -> bytes:
    if length < 56:
        return bytes([offset + length])
    size = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([offset + 55 + len(size)]) + size


@dataclass(frozen=True, slots=True)
class SignedTransaction:
    raw: bytes  #: what ``eth_sendRawTransaction`` takes
    tx_hash: str  #: ``0x`` and the Keccak-256 of ``raw``
    signing_hash: bytes
    v: int
    r: int
    s: int


def evm_address_bytes(address: str) -> bytes:
    """The 20 bytes of a ``0x`` address, whatever its case (the checksum is the caller's)."""
    if not _HEX_ADDRESS.fullmatch(address):
        raise SigningError("not a 0x address")
    return bytes.fromhex(address[2:])


def erc20_transfer_data(to: bytes, amount: int) -> bytes:
    """The calldata of ``transfer(address,uint256)``."""
    if len(to) != 20 or amount < 0 or amount >= 2**256:
        raise SigningError("not a transferable amount to a 20-byte address")
    return _TRANSFER_SELECTOR + b"\x00" * 12 + to + amount.to_bytes(32, "big")


def sign_legacy_transaction(
    private_key: int,
    *,
    nonce: int,
    gas_price: int,
    gas_limit: int,
    to: bytes,
    value: int,
    data: bytes,
    chain_id: int,
) -> SignedTransaction:
    """A legacy transaction with EIP-155 replay protection: the chain id is signed, and ``v``
    is ``recovery id + 35 + 2 * chain id``."""
    if len(to) != 20:
        raise SigningError("a recipient is 20 bytes")
    body: list[object] = [nonce, gas_price, gas_limit, to, value, data]
    signing_hash = keccak256(rlp_encode([*body, chain_id, 0, 0]))
    r, s, recid = sign_digest(private_key, signing_hash)
    v = recid + 35 + 2 * chain_id
    raw = rlp_encode([*body, v, r, s])
    return SignedTransaction(raw, "0x" + keccak256(raw).hex(), signing_hash, v, r, s)


# --- TRON -----------------------------------------------------------------------------------


def varint(number: int) -> bytes:
    """Protobuf's base-128 varint of a non-negative integer."""
    if number < 0:
        raise SigningError("a varint here is not negative")
    out = bytearray()
    while True:
        low = number & 0x7F
        number >>= 7
        if number:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def _field_varint(field: int, number: int) -> bytes:
    return varint(field << 3) + varint(number)


def _field_bytes(field: int, body: bytes) -> bytes:
    return varint(field << 3 | 2) + varint(len(body)) + body


def tron_address_bytes(address: str) -> bytes:
    """The 21 bytes of a TRON Base58Check address: ``0x41`` and the 20-byte hash."""
    try:
        raw = decode_check(address)
    except Base58Error:
        raise SigningError("not a TRON address") from None
    if len(raw) != _TRON_ADDRESS_LENGTH or raw[0] != _TRON_PREFIX:
        raise SigningError("not a TRON address")
    return raw


def trc20_transfer_data(to: str, amount: int) -> bytes:
    """The calldata of the TRC20 ``transfer(address,uint256)``: the recipient's 20 bytes, with
    TRON's ``0x41`` prefix left out."""
    return erc20_transfer_data(tron_address_bytes(to)[1:], amount)


def _contract(kind: int, type_name: str, parameter: bytes) -> bytes:
    any_value = _field_bytes(1, f"type.googleapis.com/protocol.{type_name}".encode()) + (
        _field_bytes(2, parameter)
    )
    return _field_varint(1, kind) + _field_bytes(2, any_value)


def _raw_data(
    contract: bytes,
    *,
    ref_block_bytes: bytes,
    ref_block_hash: bytes,
    expiration: int,
    timestamp: int,
    fee_limit: int = 0,
) -> bytes:
    if len(ref_block_bytes) != 2 or len(ref_block_hash) != 8:
        raise SigningError("a reference block is 2 and 8 bytes")
    raw = (
        _field_bytes(1, ref_block_bytes)
        + _field_bytes(4, ref_block_hash)
        + _field_varint(8, expiration)
        + _field_bytes(11, contract)
        + _field_varint(14, timestamp)
    )
    if fee_limit:
        raw += _field_varint(18, fee_limit)
    return raw


def tron_trx_transfer(
    owner: str,
    to: str,
    amount: int,
    *,
    ref_block_bytes: bytes,
    ref_block_hash: bytes,
    expiration: int,
    timestamp: int,
) -> bytes:
    """The raw data of a ``TransferContract``: ``amount`` sun from ``owner`` to ``to``."""
    if amount <= 0:
        raise SigningError("an amount is positive")
    parameter = (
        _field_bytes(1, tron_address_bytes(owner))
        + _field_bytes(2, tron_address_bytes(to))
        + _field_varint(3, amount)
    )
    return _raw_data(
        _contract(1, "TransferContract", parameter),
        ref_block_bytes=ref_block_bytes,
        ref_block_hash=ref_block_hash,
        expiration=expiration,
        timestamp=timestamp,
    )


def tron_trc20_transfer(
    owner: str,
    contract: str,
    to: str,
    amount: int,
    fee_limit: int,
    *,
    ref_block_bytes: bytes,
    ref_block_hash: bytes,
    expiration: int,
    timestamp: int,
) -> bytes:
    """The raw data of a ``TriggerSmartContract`` calling the token's ``transfer(to, amount)``,
    paying at most ``fee_limit`` sun for its energy."""
    if amount <= 0 or fee_limit <= 0:
        raise SigningError("an amount and a fee limit are positive")
    parameter = (
        _field_bytes(1, tron_address_bytes(owner))
        + _field_bytes(2, tron_address_bytes(contract))
        + _field_bytes(4, trc20_transfer_data(to, amount))
    )
    return _raw_data(
        _contract(31, "TriggerSmartContract", parameter),
        ref_block_bytes=ref_block_bytes,
        ref_block_hash=ref_block_hash,
        expiration=expiration,
        timestamp=timestamp,
        fee_limit=fee_limit,
    )


@dataclass(frozen=True, slots=True)
class SignedTronTransaction:
    txid: str  #: hex of the SHA-256 of the raw data
    signature: bytes  #: ``r || s || recovery id``
    transaction: bytes  #: the ``Transaction`` message: what ``broadcasthex`` takes


def sign_tron(private_key: int, raw: bytes) -> SignedTronTransaction:
    digest = hashlib.sha256(raw).digest()
    r, s, recid = sign_digest(private_key, digest)
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([recid])
    return SignedTronTransaction(
        txid=digest.hex(),
        signature=signature,
        transaction=_field_bytes(1, raw) + _field_bytes(2, signature),
    )
