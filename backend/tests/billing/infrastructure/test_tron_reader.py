"""``TronGridReader`` against TronGrid's answers (paid-plans PP.5c, S7, D22).

The shape of the answer was read from the live service on 2026-12-05 (one unkeyed GET of the
USDT contract's own, public, history) and trimmed into ``trongrid_trc20_sample.json``: a
``data`` list of ``{transaction_id, token_info{symbol, address, decimals, name},
block_timestamp (ms), from, to, type, value (a string of base units)}``, ``success``, and a
``meta`` whose ``fingerprint`` is present only while another page follows. The endpoint also
lists approvals and every token, which is why each record is filtered.

The transport is a ``httpx.MockTransport``: no test reaches the network, and no test needs a
real key.
"""

import copy
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from strategy_manager.billing.application.scan_deposits import DepositReadError, TransferBatch
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import TRON_USDT_CONTRACT, IncomingTransfer
from strategy_manager.billing.infrastructure.tron_reader import TronGridReader

SAMPLE = json.loads((Path(__file__).parent / "trongrid_trc20_sample.json").read_text("utf-8"))
ADDRESS = "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"
OTHER_ADDRESS = "TLsV52sRDL79HXGGm9yzwKibb6BeruhUzy"
KEY = "tron-reader-secret-key-0000"
TX_A = SAMPLE["data"][0]["transaction_id"]
TX_B = SAMPLE["data"][1]["transaction_id"]
#: The sample's first record's block time, ``1796487309000`` milliseconds.
AT_A = datetime(2026, 12, 5, 16, 15, 9, tzinfo=UTC)

Handler = Callable[[httpx.Request], httpx.Response]


def _record(
    tx: str = TX_A,
    *,
    to: str = ADDRESS,
    value: str = "30000000",
    kind: str = "Transfer",
    token: str = TRON_USDT_CONTRACT,
    stamp: object = SAMPLE["data"][0]["block_timestamp"],
) -> dict[str, Any]:
    record = copy.deepcopy(SAMPLE["data"][0])
    record.update(
        {"transaction_id": tx, "to": to, "value": value, "type": kind, "block_timestamp": stamp}
    )
    record["token_info"]["address"] = token
    return record


def _page(*records: dict[str, Any], fingerprint: str | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {"at": 1, "page_size": len(records)}
    if fingerprint is not None:
        meta["fingerprint"] = fingerprint
    return {"data": list(records), "success": True, "meta": meta}


async def _no_pause(seconds: float) -> None:
    del seconds


def _reader(handler: Handler, **options: Any) -> TronGridReader:
    options.setdefault("sleep", _no_pause)
    return TronGridReader(KEY, transport=httpx.MockTransport(handler), **options)


class _Pauses:
    """A ``sleep`` that records how long it was asked to wait, and waits for nothing."""

    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


async def test_requests_are_spaced_so_a_run_stays_under_the_services_rate() -> None:
    # A whole run asked TronGrid page after page with no pause, and the service answered
    # 429 (seen live 2026-12-06): every request after the first waits ``request_interval``.
    pauses = _Pauses()
    page = _page(_record(TX_A), fingerprint="next")
    reader = _reader(
        _answers(page, _page(_record(TX_B)), _page()),
        sleep=pauses,
        request_interval_seconds=0.5,
    )

    await _read(reader, ADDRESS, OTHER_ADDRESS)

    # Three requests, two pages of one address and one of the other: two pauses.
    assert pauses.seconds == [0.5, 0.5]


async def test_a_429_is_waited_out_and_the_read_goes_on() -> None:
    pauses = _Pauses()
    answers = [httpx.Response(429, text="slow down"), httpx.Response(200, json=_page(_record()))]
    reader = _reader(
        lambda request: answers.pop(0),
        sleep=pauses,
        request_interval_seconds=0.5,
        retry_pause_seconds=2.0,
    )

    [batch] = await _read(reader, ADDRESS)

    assert [t.tx_id for t in batch.transfers] == [f"{TX_A}:{ADDRESS}"]
    assert pauses.seconds == [2.0, 0.5]


async def test_a_429_that_does_not_end_is_refused_after_the_last_retry() -> None:
    pauses = _Pauses()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, text="slow down")

    reader = _reader(
        handler, sleep=pauses, request_interval_seconds=0.5, retry_pause_seconds=2.0, retries=3
    )

    with pytest.raises(DepositReadError, match="HTTP 429"):
        await _read(reader, ADDRESS)
    assert len(requests) == 4
    assert pauses.seconds == [2.0, 0.5, 4.0, 0.5, 8.0, 0.5]


async def test_any_other_refusal_is_not_retried() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, text="broken")

    with pytest.raises(DepositReadError, match="HTTP 500"):
        await _read(_reader(handler), ADDRESS)
    assert len(requests) == 1


async def _read(reader: TronGridReader, *addresses: str) -> list[TransferBatch]:
    return [batch async for batch in reader.read(list(addresses), None)]


def _answers(*pages: dict[str, Any]) -> Handler:
    queue = list(pages)
    return lambda request: httpx.Response(200, json=queue.pop(0))


async def test_the_request_is_confirmed_incoming_trc20_usdt_with_the_key_in_a_header() -> (
    None
):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_page())

    await _read(_reader(handler), ADDRESS)

    [request] = seen
    assert request.method == "GET"
    assert request.url.host == "api.trongrid.io"
    assert request.url.path == f"/v1/accounts/{ADDRESS}/transactions/trc20"
    assert dict(request.url.params) == {
        "only_to": "true",
        "only_confirmed": "true",
        "contract_address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        "limit": "200",
    }
    assert request.headers["TRON-PRO-API-KEY"] == KEY
    assert KEY not in str(request.url)


async def test_a_transfer_to_the_address_is_read_with_its_amount_and_its_id() -> None:
    [batch] = await _read(_reader(_answers(_page(_record(TX_A, value="30000000")))), ADDRESS)

    assert batch.through_block is None
    assert batch.transfers == (
        IncomingTransfer(Network.TRON, f"{TX_A}:{ADDRESS}", ADDRESS, Decimal("30"), None, AT_A),
    )


async def test_a_transfer_is_dated_by_its_blocks_timestamp_in_milliseconds() -> None:
    page = _page(_record(TX_A, stamp=1796485461123))

    [batch] = await _read(_reader(_answers(page)), ADDRESS)

    assert [t.at for t in batch.transfers] == [
        datetime(2026, 12, 5, 15, 44, 21, 123000, tzinfo=UTC)
    ]


@pytest.mark.parametrize("stamp", [None, "1796485461000", -1, 1.5, True])
async def test_a_transfer_to_the_address_with_an_unreadable_time_is_refused_not_skipped(
    stamp: object,
) -> None:
    # Undated, it could be neither credited nor told apart from one older than its address.
    page = _page(_record(stamp=stamp))

    with pytest.raises(DepositReadError, match="cannot be read"):
        await _read(_reader(_answers(page)), ADDRESS)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1", "0.000001"), ("9999999", "9.999999"), ("10000000", "10"), ("123456789", "123.456789")],
)
async def test_the_amount_is_six_decimals_exactly(value: str, expected: str) -> None:
    [batch] = await _read(_reader(_answers(_page(_record(value=value)))), ADDRESS)

    assert batch.transfers[0].amount == Decimal(expected)


async def test_approvals_other_tokens_and_transfers_not_to_the_address_are_ignored() -> None:
    page = _page(
        _record("a" * 64, kind="Approval"),
        _record("b" * 64, token="TXLAQ63Xg1NAzckPwKHvzw7CSEmLMEqcdj"),
        _record("c" * 64, to=OTHER_ADDRESS),
        _record("d" * 64),
    )

    [batch] = await _read(_reader(_answers(page)), ADDRESS)

    assert [t.tx_id for t in batch.transfers] == [f"{'d' * 64}:{ADDRESS}"]


async def test_each_address_is_asked_for_on_its_own_and_its_transfers_are_its_own() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        asked = request.url.path.split("/")[3]
        return httpx.Response(200, json=_page(_record(TX_A, to=asked)))

    [first, second] = await _read(_reader(handler), ADDRESS, OTHER_ADDRESS)

    assert [t.recipient for t in first.transfers] == [ADDRESS]
    assert [t.recipient for t in second.transfers] == [OTHER_ADDRESS]
    # One transaction paying both: two payments, told apart by the recipient (D22).
    assert first.transfers[0].tx_id != second.transfers[0].tx_id


async def test_pages_are_followed_by_their_fingerprint_until_there_is_none() -> None:
    requests: list[httpx.Request] = []
    pages = [
        _page(_record(TX_A), fingerprint="next-page"),
        _page(_record(TX_B)),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages[len(requests) - 1])

    [batch] = await _read(_reader(handler), ADDRESS)

    assert [r.url.params.get("fingerprint") for r in requests] == [None, "next-page"]
    assert [t.tx_id for t in batch.transfers] == [f"{TX_A}:{ADDRESS}", f"{TX_B}:{ADDRESS}"]


async def test_a_history_that_never_ends_is_cut_and_said_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_page(_record(f"{calls:064d}"), fingerprint="more"))

    with caplog.at_level(logging.WARNING):
        [batch] = await _read(_reader(handler, max_pages=3), ADDRESS)

    assert calls == 3
    assert len(batch.transfers) == 3
    assert any("TRON" in r.getMessage() and "3" in r.getMessage() for r in caplog.records)


async def test_two_transfers_of_one_transaction_to_one_address_are_one_payment_of_their_sum() -> (
    None
):
    page = _page(_record(TX_A, value="1000000"), _record(TX_A, value="2500000"))

    [batch] = await _read(_reader(_answers(page)), ADDRESS)

    assert [(t.tx_id, t.amount) for t in batch.transfers] == [(f"{TX_A}:{ADDRESS}", Decimal("3.5"))]


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_a_refusal_names_the_status_and_no_key(status: int) -> None:
    reader = _reader(lambda request: httpx.Response(status, text="no"))

    with pytest.raises(DepositReadError) as error:
        await _read(reader, ADDRESS)

    assert str(status) in str(error.value)
    assert KEY not in str(error.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"success": False, "error": "bad"}),
        httpx.Response(200, json={"success": True, "data": "not a list"}),
        httpx.Response(200, json={"success": True}),
    ],
    ids=["html", "list", "success-false", "data-not-a-list", "no-data"],
)
async def test_an_answer_it_cannot_read_is_refused_not_guessed(response: httpx.Response) -> None:
    with pytest.raises(DepositReadError):
        await _read(_reader(lambda request: response), ADDRESS)


async def test_a_transfer_to_the_address_with_an_unreadable_amount_is_refused_not_skipped() -> None:
    page = _page(_record(value="ten"))

    with pytest.raises(DepositReadError):
        await _read(_reader(_answers(page)), ADDRESS)


async def test_a_failure_of_the_connection_carries_no_key_whatever_the_library_says() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} with {KEY}")

    with pytest.raises(DepositReadError) as error:
        await _read(_reader(handler), ADDRESS)

    assert KEY not in str(error.value)
    assert "ConnectError" in str(error.value)


async def test_the_error_keeps_no_trace_of_the_library_error_that_held_the_key() -> None:
    # ``from None`` hides the original error from a traceback but keeps it in __context__,
    # where a logger or a debugger that walks the chain would print what the library said.
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} with {KEY}")

    with pytest.raises(DepositReadError) as error:
        await _read(_reader(handler), ADDRESS)

    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert KEY not in str(error.value)
    assert KEY not in repr(error.value)


async def test_the_key_appears_in_no_log_line_on_a_read_or_a_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        await _read(_reader(_answers(_page(_record()))), ADDRESS)
        with pytest.raises(DepositReadError):
            await _read(_reader(lambda request: httpx.Response(500)), ADDRESS)

    assert all(KEY not in record.getMessage() for record in caplog.records)
