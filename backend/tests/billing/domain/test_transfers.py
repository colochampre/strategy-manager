"""The USDT contracts and the arithmetic of a transfer's amount (paid-plans PP.5c, D22).

TRON's USDT has 6 decimals and BNB Chain's has 18: the same raw integer is a million times
apart, so a reader that mixes them up credits a million times too much or too little.
"""

from decimal import Decimal

import pytest

from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import (
    BSC_USDT_CONTRACT,
    BSC_USDT_DECIMALS,
    TRANSFER_TOPIC,
    TRON_USDT_CONTRACT,
    TRON_USDT_DECIMALS,
    from_base_units,
    normalize_address,
)


def test_the_contracts_and_decimals_are_the_published_ones() -> None:
    assert TRON_USDT_CONTRACT == "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    assert BSC_USDT_CONTRACT == "0x55d398326f99059fF775485246999027B3197955"
    assert (TRON_USDT_DECIMALS, BSC_USDT_DECIMALS) == (6, 18)


def test_the_transfer_topic_is_the_hash_of_the_erc20_event() -> None:
    from Crypto.Hash import keccak

    digest = keccak.new(digest_bits=256, data=b"Transfer(address,address,uint256)").hexdigest()

    assert TRANSFER_TOPIC == f"0x{digest}"


@pytest.mark.parametrize(
    ("raw", "decimals", "expected"),
    [
        (10_000_000, 6, "10"),
        (1, 6, "0.000001"),
        (9_999_999, 6, "9.999999"),
        (10 * 10**18, 18, "10"),
        (1, 18, "0.000000000000000001"),
        (1_234_567_890_123_456_789, 18, "1.234567890123456789"),
        (0, 6, "0"),
    ],
)
def test_an_amount_is_exact_in_the_tokens_own_decimals(
    raw: int, decimals: int, expected: str
) -> None:
    assert from_base_units(raw, decimals) == Decimal(expected)


def test_a_huge_amount_keeps_every_digit() -> None:
    raw = 123_456_789_012_345_678_901_234_567_890  # 12 digits before the 18 decimals

    assert from_base_units(raw, 18) == Decimal("123456789012.345678901234567890")


def test_a_bnb_chain_address_is_compared_without_its_case_and_a_tron_one_as_written() -> None:
    mixed = "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01"

    assert normalize_address(Network.BSC, mixed) == mixed.lower()
    assert normalize_address(Network.TRON, "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8") == (
        "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"
    )
