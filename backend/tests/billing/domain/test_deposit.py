"""Deposit addresses from an extended public key (paid-plans PP.5b, S7, D16, D19, D21).

Pinned by BIP-0032's published test vectors (public derivation of the non-hardened steps),
and by the addresses of BIP-0039's published mnemonic, ``abandon ... about`` with an empty
passphrase, at ``m/44'/195'/0'`` (TRON) and ``m/44'/60'/0'`` (BNB Chain). Those addresses
were cross-checked once against ``bip_utils`` in a scratch environment, never a project
dependency.
"""

# ruff: noqa: E501  (published test vectors: extended keys are one 111-character token)

import pytest

from strategy_manager.billing.domain.deposit import (
    InvalidExtendedKeyError,
    Network,
    deposit_address,
    derive_child_xpub,
)

# BIP-0032 test vector 1 (seed 000102030405060708090a0b0c0d0e0f).
V1_M = "xpub661MyMwAqRbcFtXgS5sYJABqqG9YLmC4Q1Rdap9gSE8NqtwybGhePY2gZ29ESFjqJoCu1Rupje8YtGqsefD265TMg7usUDFdp6W1EGMcet8"
V1_0H = "xpub68Gmy5EdvgibQVfPdqkBBCHxA5htiqg55crXYuXoQRKfDBFA1WEjWgP6LHhwBZeNK1VTsfTFUHCdrfp1bgwQ9xv5ski8PX9rL2dZXvgGDnw"
V1_0H_1 = "xpub6ASuArnXKPbfEwhqN6e3mwBcDTgzisQN1wXN9BJcM47sSikHjJf3UFHKkNAWbWMiGj7Wf5uMash7SyYq527Hqck2AxYysAA7xmALppuCkwQ"
V1_0H_1_2H = "xpub6D4BDPcP2GT577Vvch3R8wDkScZWzQzMMUm3PWbmWvVJrZwQY4VUNgqFJPMM3No2dFDFGTsxxpG5uJh7n7epu4trkrX7x7DogT5Uv6fcLW5"
V1_0H_1_2H_2 = "xpub6FHa3pjLCk84BayeJxFW2SP4XRrFd1JYnxeLeU8EqN3vDfZmbqBqaGJAyiLjTAwm6ZLRQUMv1ZACTj37sR62cfN7fe5JnJ7dh8zL4fiyLHV"
V1_0H_1_2H_2_BILLION = "xpub6H1LXWLaKsWFhvm6RVpEL9P4KfRZSW7abD2ttkWP3SSQvnyA8FSVqNTEcYFgJS2UaFcxupHiYkro49S8yGasTvXEYBVPamhGW6cFJodrTHy"

# BIP-0032 test vector 2.
V2_M = "xpub661MyMwAqRbcFW31YEwpkMuc5THy2PSt5bDMsktWQcFF8syAmRUapSCGu8ED9W6oDMSgv6Zz8idoc4a6mr8BDzTJY47LJhkJ8UB7WEGuduB"
V2_0 = "xpub69H7F5d8KSRgmmdJg2KhpAK8SR3DjMwAdkxj3ZuxV27CprR9LgpeyGmXUbC6wb7ERfvrnKZjXoUmmDznezpbZb7ap6r1D3tgFxHmwMkQTPH"
V2_0_HARD = "xpub6ASAVgeehLbnwdqV6UKMHVzgqAG8Gr6riv3Fxxpj8ksbH9ebxaEyBLZ85ySDhKiLDBrQSARLq1uNRts8RuJiHjaDMBU4Zn9h8LZNnBC5y4a"
V2_0_HARD_1 = "xpub6DF8uhdarytz3FWdA8TvFSvvAh8dP3283MY7p2V4SeE2wyWmG5mg5EwVvmdMVCQcoNJxGoWaU9DCWh89LojfZ537wTfunKau47EL2dhHKon"
V2_0_HARD_1_HARD = "xpub6ERApfZwUNrhLCkDtcHTcxd75RbzS1ed54G1LkBUHQVHQKqhMkhgbmJbZRkrgZw4koxb5JaHWkY4ALHY2grBGRjaDMzQLcgJvLJuZZvRcEL"
V2_0_HARD_1_HARD_2 = "xpub6FnCn6nSzZAw5Tw7cgR9bi15UV96gLZhjDstkXXxvCLsUXBGXPdSnLFbdpq8p9HmGsApME5hQTZ3emM2rnY5agb9rXpVGyy3bdW6EEgAtqt"

# The account xpubs of the mnemonic ``abandon ... about`` (empty passphrase).
TRON_XPUB = "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqnJokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
BSC_XPUB = "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPFsBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"

TRON_ADDRESSES = [
    "TUEZSdKsoDHQMeZwihtdoBiN46zxhGWYdH",
    "TSeJkUh4Qv67VNFwY8LaAxERygNdy6NQZK",
    "TYJPRrdB5APNeRs4R7fYZSwW3TcrTKw2gx",
    "TRhVWK5XEDkQBDevcdCWW7RW51aRncty4W",
    "TT2X2yyubp7qpAWYYNE5JQWBtoZ7ikQFsY",
]
BSC_ADDRESSES = [
    "0x9858EfFD232B4033E47d90003D41EC34EcaEda94",
    "0x6Fac4D18c912343BF86fa7049364Dd4E424Ab9C0",
    "0xb6716976A3ebe8D39aCEB04372f22Ff8e6802D7A",
    "0xF3f50213C1d2e255e4B2bAD430F8A38EEF8D718E",
    "0x51cA8ff9f1C0a99f88E86B8112eA3237F55374cA",
]


@pytest.mark.parametrize(
    ("parent", "index", "child"),
    [
        (V1_0H, 1, V1_0H_1),
        (V1_0H_1_2H, 2, V1_0H_1_2H_2),
        (V1_0H_1_2H_2, 1_000_000_000, V1_0H_1_2H_2_BILLION),
        (V2_M, 0, V2_0),
        (V2_0_HARD, 1, V2_0_HARD_1),
        (V2_0_HARD_1_HARD, 2, V2_0_HARD_1_HARD_2),
    ],
)
def test_public_derivation_reproduces_the_published_child_keys(
    parent: str, index: int, child: str
) -> None:
    assert derive_child_xpub(parent, index) == child


def test_a_hardened_index_is_refused() -> None:
    with pytest.raises(InvalidExtendedKeyError):
        derive_child_xpub(V1_M, 2**31)
    with pytest.raises(InvalidExtendedKeyError):
        derive_child_xpub(V1_M, -1)


def test_the_last_non_hardened_index_is_derivable() -> None:
    assert derive_child_xpub(V1_M, 2**31 - 1) != ""


def test_a_tampered_checksum_is_refused() -> None:
    tampered = V1_M[:-1] + ("9" if V1_M[-1] != "9" else "8")

    with pytest.raises(InvalidExtendedKeyError):
        derive_child_xpub(tampered, 0)


@pytest.mark.parametrize(
    "text",
    ["", "not a key", V1_M[:-4], V1_M + "1"],
)
def test_text_that_is_not_an_xpub_is_refused(text: str) -> None:
    with pytest.raises(InvalidExtendedKeyError):
        derive_child_xpub(text, 0)


def test_a_private_extended_key_is_refused() -> None:
    xprv = "xprv9s21ZrQH143K3QTDL4LXw2F7HEK3wJUD2nW2nRk4stbPy6cq3jPPqjiChkVvvNKmPGJxWUtg6LnF5kejMRNNU3TGtRBeJgk33yuGBxrMPHi"

    with pytest.raises(InvalidExtendedKeyError):
        derive_child_xpub(xprv, 0)


@pytest.mark.parametrize("index", range(5))
def test_tron_addresses_below_the_bip44_account(index: int) -> None:
    assert deposit_address(TRON_XPUB, Network.TRON, index) == TRON_ADDRESSES[index]


@pytest.mark.parametrize("index", range(5))
def test_bsc_addresses_below_the_bip44_account_in_eip55_case(index: int) -> None:
    assert deposit_address(BSC_XPUB, Network.BSC, index) == BSC_ADDRESSES[index]


def test_a_user_address_is_the_account_key_at_zero_and_the_index() -> None:
    external = derive_child_xpub(TRON_XPUB, 0)
    leaf = derive_child_xpub(external, 3)

    # The same chain read through the public API: the address of ``0/3``.
    assert deposit_address(TRON_XPUB, Network.TRON, 3) == TRON_ADDRESSES[3]
    assert leaf.startswith("xpub")


def test_a_tron_address_starts_with_t_and_a_bsc_one_with_0x() -> None:
    assert deposit_address(TRON_XPUB, Network.TRON, 7).startswith("T")
    assert deposit_address(TRON_XPUB, Network.BSC, 7).startswith("0x")


def test_an_index_that_is_hardened_is_refused_for_an_address() -> None:
    with pytest.raises(InvalidExtendedKeyError):
        deposit_address(TRON_XPUB, Network.TRON, 2**31)
