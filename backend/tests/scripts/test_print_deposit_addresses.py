"""``scripts/print_deposit_addresses.py``: what the owner runs on the server to see the first
addresses of each configured extended key, and compare them with their wallet before any
user sees one (paid-plans PP.5b, D16, D21).

The keys are injected by replacing the script's ``get_settings`` with a stand-in: ``Settings``
itself is never touched. The script prints no key.
"""

from types import SimpleNamespace

import print_deposit_addresses as script
import pytest

from strategy_manager.billing.domain.deposit import Network
from tests.billing.domain.test_deposit import (
    BSC_ADDRESSES,
    BSC_XPUB,
    TRON_ADDRESSES,
    TRON_XPUB,
)


def _settings(tron: str | None, bsc: str | None) -> object:
    return SimpleNamespace(deposit_xpub_tron=tron, deposit_xpub_bsc=bsc)


def test_each_configured_network_lists_its_first_addresses() -> None:
    lines, ok = script.render({Network.TRON: TRON_XPUB, Network.BSC: BSC_XPUB}, 5)
    text = "\n".join(lines)

    assert ok
    for address in [*TRON_ADDRESSES, *BSC_ADDRESSES]:
        assert address in text
    assert TRON_XPUB not in text and BSC_XPUB not in text  # a key is never printed


def test_the_count_says_how_many_addresses() -> None:
    lines, _ = script.render({Network.TRON: TRON_XPUB, Network.BSC: None}, 2)
    text = "\n".join(lines)

    assert TRON_ADDRESSES[0] in text and TRON_ADDRESSES[1] in text
    assert TRON_ADDRESSES[2] not in text


def test_a_network_with_no_key_says_it_is_not_configured() -> None:
    lines, ok = script.render({Network.TRON: None, Network.BSC: BSC_XPUB}, 1)
    text = "\n".join(lines)

    assert ok
    assert "TRON" in text and "not configured" in text
    assert BSC_ADDRESSES[0] in text


def test_an_empty_key_counts_as_not_configured() -> None:
    lines, ok = script.render({Network.TRON: "", Network.BSC: None}, 1)

    assert ok
    assert "\n".join(lines).count("not configured") == 2


def test_a_key_that_does_not_parse_is_reported_without_being_printed() -> None:
    broken = "xpubNOT-A-KEY-THAT-PARSES"

    lines, ok = script.render({Network.TRON: broken, Network.BSC: BSC_XPUB}, 1)
    text = "\n".join(lines)

    assert not ok
    assert "does not parse" in text
    assert broken not in text
    assert BSC_ADDRESSES[0] in text  # the other network is still shown


def test_main_prints_five_addresses_by_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings(TRON_XPUB, BSC_XPUB))

    assert script.main([]) == 0

    out = capsys.readouterr().out
    assert TRON_ADDRESSES[4] in out and BSC_ADDRESSES[4] in out
    assert TRON_XPUB not in out and BSC_XPUB not in out


def test_main_takes_a_count(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings(TRON_XPUB, None))

    assert script.main(["--count", "2"]) == 0

    out = capsys.readouterr().out
    assert TRON_ADDRESSES[1] in out and TRON_ADDRESSES[2] not in out
    assert "not configured" in out


def test_main_fails_when_a_key_does_not_parse(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(script, "get_settings", lambda: _settings("xpubBROKEN", None))

    assert script.main([]) == 1
    assert "xpubBROKEN" not in capsys.readouterr().out
