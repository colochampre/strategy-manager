"""``scripts/derive_deposit_keys.py``: the owner's home script that turns a BIP39 mnemonic
into each network's account ``xpub`` (paid-plans PP.5b, D16, D21).

Pinned by BIP-0032's test vector 1 (private derivation from its seed reproduces the
published ``xpub`` of every step, hardened ones included) and by BIP39's published mnemonic,
whose ``m/44'/60'/0'/0/0`` is a well-known address. The script must print no secret, store
nothing and write no file.
"""

import os
from pathlib import Path

import derive_deposit_keys as script
import pytest

from tests.billing.domain.test_deposit import (
    BSC_ADDRESSES,
    BSC_XPUB,
    TRON_ADDRESSES,
    TRON_XPUB,
    V1_0H,
    V1_0H_1,
    V1_0H_1_2H,
    V1_0H_1_2H_2,
    V1_0H_1_2H_2_BILLION,
    V1_M,
    V2_0,
    V2_0_HARD,
    V2_M,
)

H = script.HARDENED
MNEMONIC = " ".join(["abandon"] * 11 + ["about"])
SEED_1 = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
SEED_2 = bytes.fromhex(
    "fffcf9f6f3f0edeae7e4e1dedbd8d5d2cfccc9c6c3c0bdbab7b4b1aeaba8a5a29f9c999693908d8a8784817e7b7875726f6c696663605d5a5754514e4b484542"
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ((), V1_M),
        ((H,), V1_0H),
        ((H, 1), V1_0H_1),
        ((H, 1, H + 2), V1_0H_1_2H),
        ((H, 1, H + 2, 2), V1_0H_1_2H_2),
        ((H, 1, H + 2, 2, 1_000_000_000), V1_0H_1_2H_2_BILLION),
    ],
)
def test_private_derivation_reproduces_bip32_vector_1(path: tuple[int, ...], expected: str) -> None:
    assert script.xpub_at(SEED_1, path) == expected


def test_private_derivation_reproduces_bip32_vector_2() -> None:
    assert script.xpub_at(SEED_2, ()) == V2_M
    assert script.xpub_at(SEED_2, (0,)) == V2_0
    assert script.xpub_at(SEED_2, (0, H + 2147483647)) == V2_0_HARD


def test_the_seed_of_the_published_mnemonic_gives_the_two_accounts() -> None:
    seed = script.seed_from_mnemonic(MNEMONIC, "")

    assert script.xpub_at(seed, (H + 44, H + 195, H + 0)) == TRON_XPUB
    assert script.xpub_at(seed, (H + 44, H + 60, H + 0)) == BSC_XPUB


def test_a_passphrase_gives_other_keys() -> None:
    plain = script.seed_from_mnemonic(MNEMONIC, "")
    other = script.seed_from_mnemonic(MNEMONIC, "TREZOR")

    assert plain != other
    assert script.xpub_at(other, (H + 44, H + 60, H + 0)) != BSC_XPUB


def test_the_mnemonic_is_read_as_words_whatever_the_spacing_and_case() -> None:
    assert script.seed_from_mnemonic("  " + MNEMONIC.upper().replace(" ", "   ") + " ", "") == (
        script.seed_from_mnemonic(MNEMONIC, "")
    )


def test_the_report_names_each_account_key_and_its_first_addresses() -> None:
    seed = script.seed_from_mnemonic(MNEMONIC, "")

    text = "\n".join(script.render(seed, 5))

    assert TRON_XPUB in text
    assert BSC_XPUB in text
    for address in [*TRON_ADDRESSES, *BSC_ADDRESSES]:
        assert address in text
    assert "m/44'/195'/0'" in text and "m/44'/60'/0'" in text
    assert "xprv" not in text


def _answering(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """``getpass`` answers ``answers`` in order; the prompts it was asked are returned."""
    queue = iter(answers)
    prompts: list[str] = []

    def getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(queue)

    monkeypatch.setattr(script.getpass, "getpass", getpass)
    return prompts


def test_the_passphrase_prompt_says_most_wallets_have_none_and_to_press_enter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Seen 2026-12-06: the mnemonic was pasted again at the passphrase prompt, which gave
    # valid keys of another wallet; only the comparison with the wallet caught it.
    prompts = _answering(monkeypatch, MNEMONIC, "")

    script.main()
    capsys.readouterr()

    assert "Trust Wallet" in prompts[1] and "press Enter" in prompts[1]


@pytest.mark.parametrize("again", [MNEMONIC, "  " + MNEMONIC.upper() + "  "])
def test_the_mnemonic_given_again_as_the_passphrase_is_refused_and_prints_no_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], again: str
) -> None:
    _answering(monkeypatch, MNEMONIC, again)

    assert script.main() == 1

    out = capsys.readouterr()
    assert "xpub" not in out.out + out.err
    assert "passphrase is the mnemonic again" in out.err
    assert "abandon" not in out.out + out.err


def test_main_asks_without_echo_prints_the_report_and_writes_no_file(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    answers = iter([MNEMONIC, ""])
    prompts: list[str] = []

    def getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr(script.getpass, "getpass", getpass)
    monkeypatch.chdir(tmp_path)

    assert script.main() == 0

    out = capsys.readouterr()
    assert len(prompts) == 2  # the mnemonic and the passphrase, each asked without echo
    assert TRON_XPUB in out.out and BSC_XPUB in out.out
    assert TRON_ADDRESSES[0] in out.out and BSC_ADDRESSES[0] in out.out
    assert "abandon" not in out.out + out.err  # the mnemonic is never printed
    assert os.listdir(tmp_path) == []  # and nothing is written
