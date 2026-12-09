"""Derive the deposit accounts' extended public keys from a BIP39 mnemonic.

Run by the owner AT HOME, on a computer they trust, never on the server (paid-plans PP.5b,
D16, D21)::

    cd backend && uv run python scripts/derive_deposit_keys.py

It asks for the mnemonic, and then for an optional passphrase, WITHOUT echo. The passphrase
is BIP39's optional extra word, not the mnemonic again: most wallets, Trust Wallet among
them, use none, so the answer there is Enter. The mnemonic given again is refused, since it
gives valid keys of another wallet (it happened once). For each
network it prints the account's ``xpub`` (TRON at ``m/44'/195'/0'``, BNB Chain at
``m/44'/60'/0'``) and the first addresses below it (``0/0`` ... ``0/4``). The ``xpub`` goes
into the server's ``DEPOSIT_XPUB_TRON`` and ``DEPOSIT_XPUB_BSC``; the addresses are what the
owner compares with their own wallet, restored from the same mnemonic, before any user sees
one.

It stores nothing, writes no file, and never prints the mnemonic, the seed or any private
key. The private-key arithmetic lives here and nowhere in the server: the server holds only
the public keys this prints.

The mnemonic's own checksum is NOT validated (that needs BIP39's wordlist, which the
project does not carry). A typo therefore yields other keys, and other addresses, without a
warning: the comparison with the wallet is what catches it. Each address is derived from the
printed ``xpub`` by the same code the server runs.
"""

import getpass
import hashlib
import hmac
import sys
import unicodedata

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.deposit import (
    ExtendedPublicKey,
    Network,
    deposit_address,
    hash160,
    serialize_xpub,
)

HARDENED = 2**31

#: BIP44: ``m / purpose' / coin type' / account'``.
ACCOUNTS: dict[Network, tuple[str, tuple[int, ...]]] = {
    Network.TRON: ("m/44'/195'/0'", (HARDENED + 44, HARDENED + 195, HARDENED + 0)),
    Network.BSC: ("m/44'/60'/0'", (HARDENED + 44, HARDENED + 60, HARDENED + 0)),
}
ADDRESSES_SHOWN = 5


def seed_from_mnemonic(mnemonic: str, passphrase: str = "") -> bytes:
    """BIP39: PBKDF2-HMAC-SHA512, 2048 rounds, over the NFKD-normalized words, salted with
    ``"mnemonic"`` and the passphrase. The words are read whatever their spacing or case."""
    words = unicodedata.normalize("NFKD", " ".join(mnemonic.lower().split()))
    salt = unicodedata.normalize("NFKD", "mnemonic" + passphrase)
    return hashlib.pbkdf2_hmac("sha512", words.encode(), salt.encode(), 2048)


def _child(key: int, chain: bytes, index: int) -> tuple[int, bytes]:
    """BIP32's ``CKDpriv``."""
    if index >= HARDENED:
        data = b"\x00" + key.to_bytes(32, "big") + index.to_bytes(4, "big")
    else:
        point = secp256k1.multiply(secp256k1.G, key)
        assert point is not None
        data = secp256k1.compress(point) + index.to_bytes(4, "big")
    digest = hmac.new(chain, data, hashlib.sha512).digest()
    left = int.from_bytes(digest[:32], "big")
    child = (left + key) % secp256k1.N
    if left >= secp256k1.N or child == 0:
        raise ValueError("this index does not give a valid key")
    return child, digest[32:]


def _public(key: int) -> bytes:
    point = secp256k1.multiply(secp256k1.G, key)
    assert point is not None
    return secp256k1.compress(point)


def node_at(seed: bytes, path: tuple[int, ...]) -> tuple[int, bytes]:
    """The private key and chain code at ``path`` below the seed's master key. Whoever holds
    them can move funds: the only caller outside this script is the owner's home collection
    script (``collect_deposits.py``), which keeps them in memory."""
    digest = hmac.new(b"Bitcoin seed", seed, hashlib.sha512).digest()
    key, chain = int.from_bytes(digest[:32], "big"), digest[32:]
    for index in path:
        key, chain = _child(key, chain, index)
    return key, chain


def child_key(node: tuple[int, bytes], index: int) -> int:
    """The private key at ``index`` below a node from ``node_at``."""
    return _child(node[0], node[1], index)[0]


def private_key_at(seed: bytes, path: tuple[int, ...]) -> int:
    return node_at(seed, path)[0]


def read_seed() -> bytes | None:
    """Ask for the mnemonic and the passphrase WITHOUT echo and return the BIP39 seed, or
    ``None`` (after saying why on stderr) when the answers cannot be used. Shared with the
    collection script, so both ask the same questions and refuse the same mistakes."""
    mnemonic = getpass.getpass("BIP39 mnemonic (not shown): ")
    passphrase = getpass.getpass(
        "BIP39 passphrase, NOT the mnemonic again. Most wallets, Trust Wallet among them, "
        "use none: press Enter (not shown): "
    )
    if not mnemonic.strip():
        print("No mnemonic given.", file=sys.stderr)
        return None
    if passphrase and _words(passphrase) == _words(mnemonic):
        print(
            "The passphrase is the mnemonic again: that would give the keys of another "
            "wallet. Run it again and press Enter at the passphrase.",
            file=sys.stderr,
        )
        return None
    return seed_from_mnemonic(mnemonic, passphrase)


def xpub_at(seed: bytes, path: tuple[int, ...]) -> str:
    """The ``xpub`` at ``path`` (an index at or above 2^31 is hardened) below the seed's
    master key."""
    digest = hmac.new(b"Bitcoin seed", seed, hashlib.sha512).digest()
    key, chain = int.from_bytes(digest[:32], "big"), digest[32:]
    parent_fingerprint, child_number = b"\x00\x00\x00\x00", 0
    for index in path:
        parent_fingerprint = hash160(_public(key))[:4]
        key, chain = _child(key, chain, index)
        child_number = index
    return serialize_xpub(
        ExtendedPublicKey(
            depth=len(path),
            parent_fingerprint=parent_fingerprint,
            child_number=child_number,
            chain_code=chain,
            key=_public(key),
        )
    )


def render(seed: bytes, count: int = ADDRESSES_SHOWN) -> list[str]:
    """What the script prints: per network, the account's ``xpub`` and its first addresses."""
    lines: list[str] = []
    for network, (label, path) in ACCOUNTS.items():
        xpub = xpub_at(seed, path)
        lines.append(f"{network.value}  {label}")
        lines.append(f"  xpub: {xpub}")
        for index in range(count):
            lines.append(f"  0/{index}: {deposit_address(xpub, network, index)}")
        lines.append("")
    return lines


def _words(text: str) -> list[str]:
    return text.lower().split()


def main() -> int:
    seed = read_seed()
    if seed is None:
        return 1
    print()
    print("\n".join(render(seed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
