"""``scripts/collection_signing.py``: the owner's home script signs deposit collections with
nothing but the standard library and the project's secp256k1 module (paid-plans PP.5f, D26).

Pinned by EIP-155's published example transaction (whose signature is RFC 6979's), by the
widely published RFC 6979 vector for the secp256k1 key 1, and by the property that matters
most: a signature recovers to the signer's public key. The TRON encodings are pinned by bytes
an independent library (``tronpy``) produced for the same fields, once, in a scratch
environment.
"""

import hashlib

import collection_signing as sign
import pytest

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.deposit import bsc_address, keccak256, tron_address

# EIP-155's example: private key 0x4646...46, nonce 9, 20 gwei, 21000 gas, 1 ETH to 0x3535...35.
EIP155_KEY = int("46" * 32, 16)
EIP155_HASH = "daf5a779ae972f972197303d7b574746c7ef83eadac0f2791ad23db92e4c8e53"
EIP155_RAW = (
    "f86c098504a817c800825208943535353535353535353535353535353535353535880de0b6b3a76400008025a0"
    "28ef61340bd939bc2195fe537567866003e1a15d3c71ff63e1590620aa636276a067cbe9d8997f761aecb70330"
    "4b3800ccf555c9f3dc64214b297fb1966a3b6d83"
)
EIP155_R = 18515461264373351373200002665853028612451056578545711640558177340181847433846
EIP155_S = 46948507304638947509940763649030358759909902576025900602547168820602576006531


def _public(key: int) -> tuple[int, int]:
    point = secp256k1.multiply(secp256k1.G, key)
    assert point is not None
    return point


def test_eip155_example_transaction_is_signed_exactly_as_published() -> None:
    signed = sign.sign_legacy_transaction(
        EIP155_KEY,
        nonce=9,
        gas_price=20 * 10**9,
        gas_limit=21000,
        to=bytes.fromhex("35" * 20),
        value=10**18,
        data=b"",
        chain_id=1,
    )

    assert signed.signing_hash.hex() == EIP155_HASH
    assert signed.raw.hex() == EIP155_RAW
    assert signed.v == 37
    assert (signed.r, signed.s) == (EIP155_R, EIP155_S)
    assert signed.tx_hash == "0x" + keccak256(signed.raw).hex()


def test_rfc6979_vector_for_key_one() -> None:
    digest = hashlib.sha256(b"Satoshi Nakamoto").digest()

    r, s, _ = sign.sign_digest(1, digest)

    assert hex(r) == "0x934b1ea10a4b3c1757e2b0c017d0b6143ce3c9a7e6a4a49860d7a6ab210ee3d8"
    assert hex(s) == "0x2442ce9d2b916064108014783e923ec36b49743e2ffa1c4496f01a512aafd9e5"


@pytest.mark.parametrize("key", [1, 0xC0FFEE, secp256k1.N - 1, EIP155_KEY])
def test_a_signature_recovers_to_the_signer_and_is_low_s(key: int) -> None:
    for message in (b"one", b"two", b"three", b"four", b"five"):
        digest = hashlib.sha256(message).digest()

        r, s, recid = sign.sign_digest(key, digest)

        assert 0 < r < secp256k1.N
        assert 0 < s <= secp256k1.N // 2
        assert recid in (0, 1)
        assert sign.recover_public_key(digest, r, s, recid) == _public(key)


def test_a_signature_does_not_recover_to_another_key_or_message() -> None:
    digest = hashlib.sha256(b"one").digest()
    r, s, recid = sign.sign_digest(7, digest)

    assert sign.recover_public_key(hashlib.sha256(b"two").digest(), r, s, recid) != _public(7)
    assert sign.recover_public_key(digest, r, s, 1 - recid) != _public(7)


def test_signing_is_deterministic() -> None:
    digest = hashlib.sha256(b"same").digest()

    assert sign.sign_digest(99, digest) == sign.sign_digest(99, digest)


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (0, "80"),
        (15, "0f"),
        (1024, "820400"),
        (b"", "80"),
        (b"dog", "83646f67"),
        ([], "c0"),
        ([b"cat", b"dog"], "c88363617483646f67"),
        (b"a" * 56, "b838" + "61" * 56),
    ],
)
def test_rlp_matches_the_published_examples(item: object, expected: str) -> None:
    assert sign.rlp_encode(item).hex() == expected  # type: ignore[arg-type]


def test_a_bep20_transfer_is_signed_on_chain_56_with_v_from_the_chain_id() -> None:
    usdt = bytes.fromhex("55d398326f99059fF775485246999027B3197955")
    data = sign.erc20_transfer_data(bytes.fromhex("11" * 20), 1500)

    signed = sign.sign_legacy_transaction(
        EIP155_KEY,
        nonce=3,
        gas_price=10**8,
        gas_limit=60000,
        to=usdt,
        value=0,
        data=data,
        chain_id=56,
    )

    assert signed.v in (56 * 2 + 35, 56 * 2 + 36)
    assert data.hex() == (
        "a9059cbb" + "00" * 12 + "11" * 20 + (1500).to_bytes(32, "big").hex()
    )
    # The signature recovers to the signer from the signing hash.
    recovered = sign.recover_public_key(
        signed.signing_hash, signed.r, signed.s, signed.v - 35 - 2 * 56
    )
    assert recovered == _public(EIP155_KEY)


def test_a_bsc_address_hex_is_decoded_to_its_twenty_bytes() -> None:
    address = bsc_address(secp256k1.compress(_public(5)))

    assert sign.evm_address_bytes(address).hex() == address[2:].lower()


# --- TRON -----------------------------------------------------------------------------------

TRON_KEY = int("07" * 32, 16)
TRON_REF = {
    "ref_block_bytes": bytes.fromhex("4d03"),
    "ref_block_hash": bytes.fromhex("cb9ef65f80500da1"),
    "expiration": 1796744397000,
    "timestamp": 1796744337000,
}


def _tron(key: int) -> str:
    return tron_address(secp256k1.compress(_public(key)))


def test_a_tron_address_is_decoded_to_its_21_bytes_and_back() -> None:
    address = _tron(5)

    raw = sign.tron_address_bytes(address)

    assert len(raw) == 21 and raw[0] == 0x41
    assert tron_address(secp256k1.compress(_public(5))) == address


def test_a_trx_transfer_raw_data_encodes_the_fields_in_protobuf_order() -> None:
    owner, to = _tron(1), _tron(2)

    raw = sign.tron_trx_transfer(owner, to, 1_250_000, **TRON_REF)

    expected_contract = (
        b"\x08\x01"  # type: TransferContract
        + b"\x12"
        + _len(
            b"\x0a"
            + _len(b"type.googleapis.com/protocol.TransferContract")
            + b"\x12"
            + _len(
                b"\x0a\x15"
                + sign.tron_address_bytes(owner)
                + b"\x12\x15"
                + sign.tron_address_bytes(to)
                + b"\x18"
                + sign.varint(1_250_000)
            )
        )
    )
    assert raw == (
        b"\x0a\x02\x4d\x03"
        + b"\x22\x08"
        + TRON_REF["ref_block_hash"]
        + b"\x40"
        + sign.varint(1796744397000)
        + b"\x5a"
        + _len(expected_contract)
        + b"\x70"
        + sign.varint(1796744337000)
    )


def _len(body: bytes) -> bytes:
    return sign.varint(len(body)) + body


def test_a_trc20_transfer_raw_data_carries_the_contract_call_and_the_fee_limit() -> None:
    owner, to = _tron(1), _tron(2)
    contract = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

    raw = sign.tron_trc20_transfer(owner, contract, to, 2_000_000, 5_000_000, **TRON_REF)

    call = sign.trc20_transfer_data(to, 2_000_000)
    assert call[:4].hex() == "a9059cbb"
    assert call[4:36] == b"\x00" * 12 + sign.tron_address_bytes(to)[1:]
    assert call[36:] == (2_000_000).to_bytes(32, "big")
    assert b"type.googleapis.com/protocol.TriggerSmartContract" in raw
    assert sign.tron_address_bytes(contract) in raw
    assert call in raw
    assert raw.endswith(b"\x90\x01" + sign.varint(5_000_000))  # fee_limit, field 18


def test_a_tron_transaction_id_is_the_sha256_of_its_raw_data_and_the_signature_recovers() -> None:
    raw = sign.tron_trx_transfer(_tron(1), _tron(2), 1, **TRON_REF)

    signed = sign.sign_tron(TRON_KEY, raw)

    assert signed.txid == hashlib.sha256(raw).hexdigest()
    assert len(signed.signature) == 65
    r = int.from_bytes(signed.signature[:32], "big")
    s = int.from_bytes(signed.signature[32:64], "big")
    assert signed.signature[64] in (0, 1)
    assert sign.recover_public_key(
        hashlib.sha256(raw).digest(), r, s, signed.signature[64]
    ) == _public(TRON_KEY)
    # Transaction: raw_data (field 1) then one signature (field 2).
    assert signed.transaction == (
        b"\x0a" + sign.varint(len(raw)) + raw + b"\x12\x41" + signed.signature
    )


def test_varint_matches_protobuf() -> None:
    assert sign.varint(0) == b"\x00"
    assert sign.varint(150) == b"\x96\x01"
    assert sign.varint(300) == b"\xac\x02"
