"""``scripts/collect_deposits.py``: what the owner runs AT HOME to move what users paid into
their deposit addresses to the owner's wallet (paid-plans PP.5f, D17, D26).

The chains are fakes that record what they were asked to read and to send, so a test can say
what was and was not sent, and who signed it: the fake names the address of the private key it
was handed. The seed is BIP39's published test mnemonic. Nothing reaches a network, and the
script must print no mnemonic, passphrase, private key or signature.
"""

import getpass
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import collect_deposits as script
import collection_chains as chains
import httpx
import pytest

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.deposit import Network, bsc_address, tron_address
from tests.billing.domain.test_deposit import BSC_ADDRESSES, TRON_ADDRESSES

MNEMONIC = " ".join(["abandon"] * 11 + ["about"])
GAS = {
    Network.TRON: "TLrpNTBuCpGMrB9TyVwgEhNVRhtWEQPHh4",  # m/44'/195'/1'/0/0
    Network.BSC: "0x78839F6054d7ed13918bAe0473BA31b1Ca9D7265",  # m/44'/60'/1'/0/0
}
DEPOSITS = {Network.TRON: TRON_ADDRESSES, Network.BSC: BSC_ADDRESSES}


def _address_of(key: int, network: Network) -> str:
    point = secp256k1.multiply(secp256k1.G, key)
    assert point is not None
    compressed = secp256k1.compress(point)
    return tron_address(compressed) if network is Network.TRON else bsc_address(compressed)


TRON_DESTINATION = _address_of(0xCAFE, Network.TRON)
BSC_DESTINATION = _address_of(0xCAFE, Network.BSC)


def _flip_case(address: str) -> str:
    """The same address with one letter's case flipped: still mixed case, and so a checksum
    that no longer matches."""
    position = next(i for i, char in enumerate(address) if i > 1 and char.isalpha())
    flipped = address[:position] + address[position].swapcase() + address[position + 1 :]
    letters = [c for c in flipped[2:] if c.isalpha()]
    assert any(c.isupper() for c in letters) and any(c.islower() for c in letters)
    return flipped


class _Everywhere(dict[str, Any]):
    """Answers the same for every address, whichever seed they were derived from."""

    def __init__(self, value: Any) -> None:
        super().__init__()
        self.value = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.value

    def __getitem__(self, key: str) -> Any:
        return self.value


@dataclass
class FakeChain:
    network: Network
    gas_balance: int
    readings: dict[str, chains.Reading]
    estimates: dict[str, chains.Estimate]
    fail_read: set[str] = field(default_factory=set)
    fail_prepare: bool = False
    fail_top_up: dict[str, Exception] = field(default_factory=dict)
    fail_collect: dict[str, Exception] = field(default_factory=dict)
    events: list[tuple[Any, ...]] = field(default_factory=list)

    @property
    def native_symbol(self) -> str:
        return "TRX" if self.network is Network.TRON else "BNB"

    @property
    def native_decimals(self) -> int:
        return 6 if self.network is Network.TRON else 18

    @property
    def usdt_decimals(self) -> int:
        return self.native_decimals

    def prepare(self) -> None:
        self.events.append(("prepare",))
        if self.fail_prepare:
            raise chains.ChainReadError("the endpoint did not answer")

    def native_balance(self, address: str) -> int:
        self.events.append(("balance", address))
        return self.gas_balance

    def read(self, address: str) -> chains.Reading:
        self.events.append(("read", address))
        if address in self.fail_read:
            raise chains.ChainReadError("a read failed")
        return self.readings.get(address, chains.Reading(usdt=0, native=0))

    def estimate(self, address: str, destination: str, reading: chains.Reading) -> chains.Estimate:
        self.events.append(("estimate", address, destination, reading.usdt))
        return self.estimates[address]

    def top_up(self, key: int, gas_address: str, address: str, amount: int) -> str:
        signer = _address_of(key, self.network)
        self.events.append(("top_up", signer, gas_address, address, amount))
        if address in self.fail_top_up:
            raise self.fail_top_up[address]
        return f"topup-{address[-4:]}"

    def collect(self, key: int, address: str, destination: str, amount: int, limit: int) -> str:
        signer = _address_of(key, self.network)
        self.events.append(("collect", signer, address, destination, amount, limit))
        if address in self.fail_collect:
            raise self.fail_collect[address]
        return f"collect-{address[-4:]}"

    def sent(self) -> list[tuple[Any, ...]]:
        return [e for e in self.events if e[0] in ("top_up", "collect")]


def _tron_chain(**changes: Any) -> FakeChain:
    # 12.5 USDT at index 0, 5 USDT at index 1, nothing at 2; a transfer costs 0.8 TRX.
    base: dict[str, Any] = {
        "network": Network.TRON,
        "gas_balance": 50_000_000,
        "readings": {
            TRON_ADDRESSES[0]: chains.Reading(usdt=12_500_000, native=0, activated=False),
            TRON_ADDRESSES[1]: chains.Reading(usdt=5_000_000, native=2_000_000),
        },
        "estimates": {
            TRON_ADDRESSES[0]: chains.Estimate(
                cost=800_000, topup=1_000_000, spend=1_100_000, limit=9_000_000
            ),
            TRON_ADDRESSES[1]: chains.Estimate(cost=800_000, topup=0, spend=0, limit=8_000_000),
        },
    }
    base.update(changes)
    return FakeChain(**base)


def _bsc_chain(**changes: Any) -> FakeChain:
    base: dict[str, Any] = {
        "network": Network.BSC,
        "gas_balance": 10**17,
        "readings": {
            BSC_ADDRESSES[0]: chains.Reading(usdt=30 * 10**18, native=0),
            BSC_ADDRESSES[1]: chains.Reading(usdt=2 * 10**18, native=0),
        },
        "estimates": {
            BSC_ADDRESSES[0]: chains.Estimate(
                cost=9 * 10**12, topup=8 * 10**12, spend=9 * 10**12, limit=72_000
            ),
            BSC_ADDRESSES[1]: chains.Estimate(
                cost=9 * 10**12, topup=8 * 10**12, spend=9 * 10**12, limit=72_000
            ),
        },
    }
    base.update(changes)
    return FakeChain(**base)


@dataclass
class Run:
    code: int
    out: str
    err: str
    prompts: list[str]
    made: list[Network]


def _run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    fakes: Mapping[Network, FakeChain],
    answers: tuple[str, ...] = (MNEMONIC, ""),
    environ: Mapping[str, str] | None = None,
) -> Run:
    queue = iter(answers)
    prompts: list[str] = []

    def ask(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(queue)

    monkeypatch.setattr(getpass, "getpass", ask)
    made: list[Network] = []

    def make(network: Network, args: Any, env: Mapping[str, str]) -> FakeChain:
        made.append(network)
        return fakes[network]

    code = script.main(argv, make_chain=make, environ=environ or {})
    captured = capsys.readouterr()
    return Run(code, captured.out, captured.err, prompts, made)


TRON_ARGS = [
    "--tron-count", "3", "--tron-destination", TRON_DESTINATION, "--trx-price", "1",
]  # fmt: skip
BSC_ARGS = [
    "--bsc-count", "3", "--bsc-destination", BSC_DESTINATION, "--bnb-price", "600",
]  # fmt: skip


def test_the_mnemonic_and_the_passphrase_are_asked_without_echo(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run(monkeypatch, capsys, TRON_ARGS, {Network.TRON: _tron_chain()})

    assert len(run.prompts) == 2
    assert "mnemonic" in run.prompts[0] and "not shown" in run.prompts[0]
    assert "passphrase" in run.prompts[1] and "press Enter" in run.prompts[1]


def test_the_mnemonic_given_again_as_the_passphrase_is_refused_before_anything_is_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _tron_chain()
    run = _run(monkeypatch, capsys, TRON_ARGS, {Network.TRON: fake}, answers=(MNEMONIC, MNEMONIC))

    assert run.code == 1
    assert "passphrase is the mnemonic again" in run.err
    assert fake.events == [] and run.made == []
    assert "abandon" not in run.out + run.err


def test_a_preview_reads_everything_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _tron_chain()

    run = _run(monkeypatch, capsys, TRON_ARGS, {Network.TRON: fake})

    assert run.code == 0
    assert fake.sent() == []
    assert ("read", TRON_ADDRESSES[0]) in fake.events
    assert ("read", TRON_ADDRESSES[2]) in fake.events  # every address in the range is read
    assert ("balance", GAS[Network.TRON]) in fake.events
    assert "Preview only" in run.out and "--confirm" in run.out


def test_the_preview_shows_per_address_its_index_balance_cost_and_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run(monkeypatch, capsys, TRON_ARGS, {Network.TRON: _tron_chain()})

    lines = run.out.splitlines()
    first = next(line for line in lines if TRON_ADDRESSES[0] in line)
    second = next(line for line in lines if TRON_ADDRESSES[1] in line)
    assert "[0]" in first and "12.5 USDT" in first
    assert "0.8 TRX" in first and "0.8 USDT" in first and "COLLECT" in first
    assert "[1]" in second and "5 USDT" in second and "SKIP" in second  # 16% of its USDT
    assert not any(TRON_ADDRESSES[2] in line and "COLLECT" in line for line in lines)


def test_the_preview_shows_per_network_the_total_the_cost_and_the_gas_balance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run(monkeypatch, capsys, TRON_ARGS, {Network.TRON: _tron_chain()})

    assert f"Gas address: {GAS[Network.TRON]}" in run.out
    assert "balance 50 TRX" in run.out  # the gas address's address and balance are printed
    assert "m/44'/195'/1'/0/0" in run.out
    assert f"Destination: {TRON_DESTINATION}" in run.out
    assert "To collect: 12.5 USDT from 1 of 2 addresses" in run.out
    assert "cost 0.8 TRX" in run.out
    assert "the gas address needs 1.1 TRX and holds 50 TRX: enough" in run.out


def test_a_cost_above_the_share_of_an_address_skips_it_and_the_share_can_be_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    default = _tron_chain()
    _run(monkeypatch, capsys, [*TRON_ARGS, "--confirm"], {Network.TRON: default})
    wide = _tron_chain()
    run = _run(
        monkeypatch, capsys, [*TRON_ARGS, "--max-cost-pct", "20", "--confirm"], {Network.TRON: wide}
    )

    collected_default = [e[2] for e in default.sent() if e[0] == "collect"]
    collected_wide = [e[2] for e in wide.sent() if e[0] == "collect"]
    assert collected_default == [TRON_ADDRESSES[0]]  # 0.8 of 5 is 16%: above 10%
    assert collected_wide == [TRON_ADDRESSES[0], TRON_ADDRESSES[1]]  # and under 20%
    assert run.code == 0


def test_confirm_sends_the_top_up_then_the_usdt_of_each_worthwhile_address_in_order(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _tron_chain()
    estimates = fake.estimates
    fake.readings[TRON_ADDRESSES[1]] = chains.Reading(usdt=50_000_000, native=2_000_000)

    run = _run(monkeypatch, capsys, [*TRON_ARGS, "--confirm"], {Network.TRON: fake})

    assert run.code == 0
    assert fake.sent() == [
        ("top_up", GAS[Network.TRON], GAS[Network.TRON], TRON_ADDRESSES[0], 1_000_000),
        (
            "collect", TRON_ADDRESSES[0], TRON_ADDRESSES[0], TRON_DESTINATION,
            12_500_000, estimates[TRON_ADDRESSES[0]].limit,
        ),  # fmt: skip
        # no top-up for index 1: it already holds the TRX its transfer may burn
        (
            "collect", TRON_ADDRESSES[1], TRON_ADDRESSES[1], TRON_DESTINATION,
            50_000_000, estimates[TRON_ADDRESSES[1]].limit,
        ),  # fmt: skip
    ]
    assert "topup-" in run.out and "collect-" in run.out  # the transaction ids are shown


def test_every_send_is_signed_by_the_key_of_its_own_address(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _bsc_chain()

    _run(monkeypatch, capsys, [*BSC_ARGS, "--confirm"], {Network.BSC: fake})

    top_ups = [e for e in fake.sent() if e[0] == "top_up"]
    collections = [e for e in fake.sent() if e[0] == "collect"]
    assert top_ups and collections
    assert all(e[1] == GAS[Network.BSC] for e in top_ups)  # the gas address pays the top-ups
    assert [e[1] for e in collections] == [e[2] for e in collections]  # an address moves its own
    assert [e[2] for e in collections] == [BSC_ADDRESSES[0], BSC_ADDRESSES[1]]


def test_addresses_without_usdt_are_not_estimated_or_sent_to(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _tron_chain()

    _run(monkeypatch, capsys, [*TRON_ARGS, "--confirm"], {Network.TRON: fake})

    assert not any(e[0] == "estimate" and e[1] == TRON_ADDRESSES[2] for e in fake.events)
    assert not any(TRON_ADDRESSES[2] in e for e in fake.sent())


def test_a_confirm_that_the_gas_address_cannot_fund_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _tron_chain(gas_balance=1_000_000)  # the top-up alone needs 1.1 TRX

    run = _run(monkeypatch, capsys, [*TRON_ARGS, "--confirm"], {Network.TRON: fake})

    assert run.code == 1
    assert fake.sent() == []
    assert "NOT enough" in run.out and "short by 0.1 TRX" in run.out
    assert "nothing was sent" in run.out


def test_a_preview_that_the_gas_address_cannot_fund_says_so_and_still_succeeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run(monkeypatch, capsys, TRON_ARGS, {Network.TRON: _tron_chain(gas_balance=0)})

    assert run.code == 0
    assert "NOT enough" in run.out


def test_a_network_whose_read_fails_is_skipped_and_nothing_is_sent_on_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = _tron_chain(fail_read={TRON_ADDRESSES[1]})
    healthy = _bsc_chain()

    run = _run(
        monkeypatch,
        capsys,
        [*TRON_ARGS, *BSC_ARGS, "--confirm"],
        {Network.TRON: broken, Network.BSC: healthy},
    )

    assert run.code == 1
    assert broken.sent() == []
    assert "TRON: skipped" in run.out and "a read failed" in run.out
    assert [e[0] for e in healthy.sent()].count("collect") == 2  # the other network goes on


def test_a_network_that_cannot_be_prepared_is_skipped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = _bsc_chain(fail_prepare=True)

    run = _run(monkeypatch, capsys, [*BSC_ARGS, "--confirm"], {Network.BSC: broken})

    assert run.code == 1
    assert broken.sent() == [] and not any(e[0] == "read" for e in broken.events)
    assert "BSC: skipped" in run.out and "the endpoint did not answer" in run.out


def test_a_failed_confirmation_stops_the_network_and_says_what_was_and_was_not_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _tron_chain()
    fake.readings[TRON_ADDRESSES[1]] = chains.Reading(usdt=50_000_000, native=0)
    fake.estimates[TRON_ADDRESSES[1]] = chains.Estimate(
        cost=800_000, topup=1_000_000, spend=1_100_000, limit=8_000_000
    )
    fake.readings[TRON_ADDRESSES[2]] = chains.Reading(usdt=40_000_000, native=0)
    fake.estimates[TRON_ADDRESSES[2]] = fake.estimates[TRON_ADDRESSES[1]]
    fake.fail_collect[TRON_ADDRESSES[1]] = chains.NotConfirmed(
        "the transaction ended in REVERT", "ab" * 32
    )
    other = _bsc_chain()

    run = _run(
        monkeypatch,
        capsys,
        [*TRON_ARGS, *BSC_ARGS, "--confirm"],
        {Network.TRON: fake, Network.BSC: other},
    )

    assert run.code == 1
    sent_to = [(e[0], e[3] if e[0] == "top_up" else e[2]) for e in fake.sent()]
    assert sent_to == [
        ("top_up", TRON_ADDRESSES[0]),
        ("collect", TRON_ADDRESSES[0]),
        ("top_up", TRON_ADDRESSES[1]),
        ("collect", TRON_ADDRESSES[1]),  # the one that failed; nothing for index 2
    ]
    assert "STOPPED at [1]" in run.out and "REVERT" in run.out
    assert "ab" * 32 in run.out and "may be on the chain" in run.out
    sent_line = next(line for line in run.out.splitlines() if line.startswith("  Sent:"))
    not_sent_line = next(line for line in run.out.splitlines() if line.startswith("  Not sent:"))
    assert "[0]" in sent_line and "[1]" not in sent_line and "[2]" not in sent_line
    assert "[2]" in not_sent_line and "[0]" not in not_sent_line and "[1]" not in not_sent_line
    assert not any(e[0] == "collect" and e[2] == TRON_ADDRESSES[2] for e in fake.events)
    assert [e[0] for e in other.sent()].count("collect") == 2  # BNB Chain was not stopped


def test_a_refused_top_up_stops_the_network_before_the_usdt_moves(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _bsc_chain(fail_top_up={BSC_ADDRESSES[0]: chains.SendRefused("insufficient funds")})

    run = _run(monkeypatch, capsys, [*BSC_ARGS, "--confirm"], {Network.BSC: fake})

    assert run.code == 1
    assert [e[0] for e in fake.sent()] == ["top_up"]  # nothing else is tried, nothing retried
    assert "STOPPED at [0]" in run.out and "insufficient funds" in run.out
    assert "refused" in run.out and "not on the chain" in run.out


def test_a_read_that_fails_while_sending_stops_the_network_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _bsc_chain(
        fail_collect={BSC_ADDRESSES[0]: chains.ChainReadError("a nonce cannot be read")}
    )

    run = _run(monkeypatch, capsys, [*BSC_ARGS, "--confirm"], {Network.BSC: fake})

    assert run.code == 1
    assert [e[0] for e in fake.sent()] == ["top_up", "collect"]
    assert "STOPPED at [0]" in run.out and "a nonce cannot be read" in run.out


@pytest.mark.parametrize(
    ("network", "destination", "why"),
    [
        (Network.TRON, TRON_ADDRESSES[2], "is a deposit address"),  # in the range
        (Network.TRON, GAS[Network.TRON], "is the gas address"),
        (Network.BSC, BSC_ADDRESSES[1], "is a deposit address"),
        (Network.BSC, BSC_ADDRESSES[1].lower(), "is a deposit address"),  # whatever its case
        (Network.BSC, GAS[Network.BSC], "is the gas address"),
        (Network.BSC, GAS[Network.BSC].lower(), "is the gas address"),
    ],
)
def test_a_destination_that_is_a_deposit_address_or_the_gas_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    network: Network,
    destination: str,
    why: str,
) -> None:
    fake = _tron_chain() if network is Network.TRON else _bsc_chain()
    flag = "tron" if network is Network.TRON else "bsc"
    price = "--trx-price" if network is Network.TRON else "--bnb-price"

    run = _run(
        monkeypatch,
        capsys,
        [f"--{flag}-count", "3", f"--{flag}-destination", destination, price, "1", "--confirm"],
        {network: fake},
    )

    assert run.code == 2
    assert fake.events == [] and run.made == []  # nothing was read, let alone sent
    assert "destination" in run.err and why in run.err


def test_a_deposit_address_outside_the_range_is_a_possible_destination_by_this_rule(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _bsc_chain()

    run = _run(
        monkeypatch,
        capsys,
        ["--bsc-count", "3", "--bsc-destination", BSC_ADDRESSES[3], "--bnb-price", "600"],
        {Network.BSC: fake},
    )

    assert run.code == 0  # the range is what the server assigned: index 3 is not a user's


@pytest.mark.parametrize(
    ("flag", "destination"),
    [
        ("tron", TRON_DESTINATION[:-1] + ("a" if TRON_DESTINATION[-1] != "a" else "b")),  # checksum
        ("tron", "not an address"),
        ("tron", BSC_DESTINATION),  # the other network's
        ("tron", TRON_DESTINATION[:20]),
        ("bsc", "0x" + "ab" * 19),  # short
        ("bsc", "0x" + "zz" * 20),
        ("bsc", TRON_DESTINATION),
        ("bsc", _flip_case(BSC_DESTINATION)),  # bad EIP-55 checksum
    ],
)
def test_a_malformed_destination_is_refused_before_anything_is_read(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    destination: str,
) -> None:
    assert destination != (TRON_DESTINATION if flag == "tron" else BSC_DESTINATION)
    price = "--trx-price" if flag == "tron" else "--bnb-price"
    fakes = {Network.TRON: _tron_chain(), Network.BSC: _bsc_chain()}

    run = _run(
        monkeypatch,
        capsys,
        [f"--{flag}-count", "3", f"--{flag}-destination", destination, price, "1", "--confirm"],
        fakes,
    )

    assert run.code == 2
    assert run.made == [] and run.prompts == []  # not even the mnemonic was asked
    assert "destination" in run.err


def test_a_lower_case_bnb_chain_destination_has_no_checksum_to_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _bsc_chain()

    run = _run(
        monkeypatch,
        capsys,
        ["--bsc-count", "3", "--bsc-destination", BSC_DESTINATION.lower(), "--bnb-price", "600"],
        {Network.BSC: fake},
    )

    assert run.code == 0
    assert f"Destination: {BSC_DESTINATION.lower()}" in run.out


def test_the_eip55_check_agrees_with_the_server_s_address_encoding() -> None:
    for address in BSC_ADDRESSES:
        assert script.is_valid_bsc_address(address)
        assert script.is_valid_bsc_address(address.lower())
        assert not script.is_valid_bsc_address(_flip_case(address))
        assert script.is_valid_bsc_address("0x" + address[2:].upper())  # no checksum to check


@pytest.mark.parametrize(
    "argv",
    [
        [],  # no network at all
        ["--tron-count", "3", "--trx-price", "1"],  # no destination
        ["--tron-destination", TRON_DESTINATION, "--trx-price", "1"],  # no count
        ["--tron-count", "3", "--tron-destination", TRON_DESTINATION],  # no price
        ["--tron-count", "-1", "--tron-destination", TRON_DESTINATION, "--trx-price", "1"],
        ["--tron-count", "3", "--tron-destination", TRON_DESTINATION, "--trx-price", "0"],
        [*TRON_ARGS, "--max-cost-pct", "0"],
        [*TRON_ARGS, "--max-cost-pct", "101"],
    ],
)
def test_arguments_that_cannot_be_acted_on_are_refused_before_the_mnemonic_is_asked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    run = _run(monkeypatch, capsys, argv, {Network.TRON: _tron_chain()})

    assert run.code == 2
    assert run.prompts == [] and run.made == []


def test_a_network_with_a_count_of_zero_is_not_collected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run(
        monkeypatch,
        capsys,
        [*BSC_ARGS, "--tron-count", "0", "--tron-destination", TRON_DESTINATION],
        {Network.BSC: _bsc_chain()},
    )

    assert run.code == 0
    assert run.made == [Network.BSC]


def test_nothing_secret_is_printed_stored_or_left_behind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    secret_passphrase = "hunter2-passphrase"
    seed = script.derive.seed_from_mnemonic(MNEMONIC, secret_passphrase)
    hard = 2**31
    keys = [
        script.derive.private_key_at(seed, (hard + 44, hard + 60, hard + 1, 0, 0)),  # gas
        script.derive.private_key_at(seed, (hard + 44, hard + 60, hard + 0, 0, 0)),  # index 0
    ]
    fake = _bsc_chain(
        readings=_Everywhere(chains.Reading(usdt=30 * 10**18, native=0)),
        estimates=_Everywhere(
            chains.Estimate(cost=9 * 10**12, topup=8 * 10**12, spend=9 * 10**12, limit=72_000)
        ),
    )

    run = _run(
        monkeypatch,
        capsys,
        [*BSC_ARGS, "--confirm"],
        {Network.BSC: fake},
        answers=(MNEMONIC, secret_passphrase),
    )

    text = run.out + run.err
    assert run.code == 0
    assert "abandon" not in text and secret_passphrase not in text
    assert seed.hex() not in text
    for key in keys:
        assert hex(key)[2:] not in text and str(key) not in text
    assert os.listdir(tmp_path) == []
    # With a passphrase the seed is another, so the gas address is another: the keys follow it.
    top_ups = [e for e in fake.sent() if e[0] == "top_up"]
    assert len(top_ups) == 3 and fake.events[0] == ("prepare",)
    assert all(e[1] != GAS[Network.BSC] and e[1] == e[2] for e in top_ups)
    assert _address_of(keys[0], Network.BSC) == top_ups[0][1]
    assert _address_of(keys[1], Network.BSC) == next(
        e[2] for e in fake.sent() if e[0] == "collect"
    )


def test_the_trongrid_key_comes_from_the_environment_and_is_never_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, json={"chainParameter": []})

    args = script.parse_args([*TRON_ARGS])

    chain = script.make_chain(
        Network.TRON, args, {"TRONGRID_API_KEY": "grid-secret"}, httpx.MockTransport(handler)
    )
    with pytest.raises(chains.ChainReadError):
        chain.prepare()  # the fee schedule is empty: a failed read, and the key was sent
    without = script.make_chain(Network.TRON, args, {}, httpx.MockTransport(handler))
    with pytest.raises(chains.ChainReadError):
        without.prepare()

    assert seen[0]["TRON-PRO-API-KEY"] == "grid-secret"
    assert "TRON-PRO-API-KEY" not in seen[1]
    assert "grid-secret" not in capsys.readouterr().out


def test_the_endpoints_can_be_chosen_and_default_to_public_ones() -> None:
    args = script.parse_args(TRON_ARGS)
    assert args.trongrid_url == "https://api.trongrid.io"
    assert args.bsc_rpc.startswith("https://")
    custom = script.parse_args([*TRON_ARGS, "--bsc-rpc", "https://rpc.example"])
    assert custom.bsc_rpc == "https://rpc.example"
