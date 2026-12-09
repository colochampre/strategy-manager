"""``scripts/collection_chains.py``: how the owner's home script reads and writes BNB Chain and
TRON (paid-plans PP.5f, D26).

Nothing reaches a network: every client is given an ``httpx.MockTransport``, as the server's
readers are tested. The node is a fake that records every request, so a test can say what was
asked, what was sent, and in what order. The transactions the clients send are the ones the
signing module produces for the same fields: signing is deterministic, so equality of bytes
says that what was signed is exactly what the script built, and nothing a node answered.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

import collection_chains as chains
import collection_signing as sign
import httpx
import pytest

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.deposit import bsc_address, keccak256, tron_address
from strategy_manager.billing.domain.transfers import BSC_USDT_CONTRACT, TRON_USDT_CONTRACT

GAS_KEY = 0xA11CE
KEY = 0xB0B
DESTINATION_KEY = 0xCAFE


def _compressed(key: int) -> bytes:
    point = secp256k1.multiply(secp256k1.G, key)
    assert point is not None
    return secp256k1.compress(point)


BSC_GAS, BSC_ADDR, BSC_DEST = (bsc_address(_compressed(k)) for k in (GAS_KEY, KEY, DESTINATION_KEY))
TRON_GAS, TRON_ADDR, TRON_DEST = (
    tron_address(_compressed(k)) for k in (GAS_KEY, KEY, DESTINATION_KEY)
)


class Slept:
    """A ``sleep`` that does not sleep and remembers how long it was asked to."""

    def __init__(self) -> None:
        self.asked: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.asked.append(seconds)


# --- BNB Chain ------------------------------------------------------------------------------


class RpcError:
    def __init__(self, code: int, message: str) -> None:
        self.code, self.message = code, message


class FakeNode:
    """A JSON-RPC node: ``answers`` maps a method to a result, or a function of its params
    that returns one (a ``RpcError`` is answered as an error)."""

    def __init__(self, **answers: Any) -> None:
        self.answers: dict[str, Any] = dict(answers)
        self.calls: list[tuple[str, list[Any]]] = []
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        self.calls.append((method, params))
        self.urls.append(str(request.url))
        answer = self.answers[method]
        result = answer(params) if callable(answer) else answer
        if isinstance(result, RpcError):
            payload = {"jsonrpc": "2.0", "id": body["id"], "error": vars(result)}
        else:
            payload = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        return httpx.Response(200, json=payload)

    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]


def _bsc(node: FakeNode, sleep: Slept | None = None, **options: Any) -> chains.BscChain:
    return chains.BscChain(
        "https://rpc.example/bsc",
        transport=httpx.MockTransport(node),
        sleep=sleep or Slept(),
        **options,
    )


def _hexint(number: int) -> str:
    return hex(number)


def _word(number: int) -> str:
    return "0x" + number.to_bytes(32, "big").hex()


def _ready_node(**extra: Any) -> FakeNode:
    answers: dict[str, Any] = {
        "eth_chainId": "0x38",
        "eth_gasPrice": _hexint(10**8),
        "eth_getBalance": _hexint(0),
        "eth_call": _word(0),
        "eth_estimateGas": _hexint(60_000),
        "eth_getTransactionCount": _hexint(0),
    }
    answers.update(extra)
    return FakeNode(**answers)


def test_bnb_chain_is_refused_when_the_node_is_not_chain_56() -> None:
    node = _ready_node(eth_chainId="0x1")
    chain = _bsc(node)

    with pytest.raises(chains.ChainReadError, match="chain"):
        chain.prepare()


def test_bnb_chain_reads_the_usdt_and_native_balances_in_base_units() -> None:
    node = _ready_node(
        eth_getBalance=_hexint(3 * 10**15),
        eth_call=_word(25 * 10**18),
    )
    chain = _bsc(node)
    chain.prepare()

    reading = chain.read(BSC_ADDR)

    assert (reading.usdt, reading.native) == (25 * 10**18, 3 * 10**15)
    assert chain.native_balance(BSC_GAS) == 3 * 10**15
    call = next(params for method, params in node.calls if method == "eth_call")
    assert call[0]["to"].lower() == BSC_USDT_CONTRACT.lower()
    assert call[0]["data"] == "0x70a08231" + "00" * 12 + BSC_ADDR[2:].lower()
    assert call[1] == "latest"


def test_the_bnb_chain_estimate_tops_up_what_the_address_lacks_and_costs_both_transfers() -> None:
    node = _ready_node()
    chain = _bsc(node)
    chain.prepare()
    reading = chains.Reading(usdt=7 * 10**18, native=5 * 10**12)

    estimate = chain.estimate(BSC_ADDR, BSC_DEST, reading)

    price = 10**8
    assert estimate.limit == 72_000  # the estimate and a fifth
    assert estimate.topup == 72_000 * price - 5 * 10**12
    assert estimate.cost == (60_000 + 21_000) * price
    assert estimate.spend == estimate.topup + 21_000 * price
    call = next(params for method, params in node.calls if method == "eth_estimateGas")
    assert call[0]["from"].lower() == BSC_ADDR.lower()
    assert call[0]["to"].lower() == BSC_USDT_CONTRACT.lower()
    assert call[0]["data"] == "0x" + sign.erc20_transfer_data(
        sign.evm_address_bytes(BSC_DEST), 7 * 10**18
    ).hex()


def test_the_bnb_chain_estimate_asks_for_nothing_when_the_address_already_holds_enough() -> None:
    chain = _bsc(_ready_node())
    chain.prepare()

    estimate = chain.estimate(
        BSC_ADDR, BSC_DEST, chains.Reading(usdt=7 * 10**18, native=10**13)
    )

    assert estimate.topup == 0 and estimate.spend == 0
    assert estimate.cost == 60_000 * 10**8  # no transfer from the gas address, so no cost for it


def test_a_bnb_chain_estimate_that_fails_is_a_failed_read() -> None:
    node = _ready_node(eth_estimateGas=RpcError(3, "execution reverted"))
    chain = _bsc(node)
    chain.prepare()

    with pytest.raises(chains.ChainReadError, match="eth_estimateGas"):
        chain.estimate(BSC_ADDR, BSC_DEST, chains.Reading(usdt=1, native=0))


def _receipts(*answers: Any) -> Callable[[list[Any]], Any]:
    queue = list(answers)

    def answer(params: list[Any]) -> Any:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return answer


def test_a_bnb_chain_top_up_is_signed_locally_sent_and_waited_for() -> None:
    sent: list[str] = []
    node = _ready_node(
        eth_getTransactionCount=_hexint(4),
        eth_getTransactionReceipt=_receipts(None, None, {"status": "0x1"}),
    )
    slept = Slept()
    chain = _bsc(node, slept, poll_seconds=3)
    chain.prepare()
    expected = sign.sign_legacy_transaction(
        GAS_KEY,
        nonce=4,
        gas_price=10**8,
        gas_limit=21_000,
        to=sign.evm_address_bytes(BSC_ADDR),
        value=123_456,
        data=b"",
        chain_id=56,
    )
    node.answers["eth_sendRawTransaction"] = lambda params: (
        sent.append(params[0]) or expected.tx_hash
    )

    txid = chain.top_up(GAS_KEY, BSC_GAS, BSC_ADDR, 123_456)

    assert txid == expected.tx_hash
    assert sent == ["0x" + expected.raw.hex()]
    nonce_call = next(p for m, p in node.calls if m == "eth_getTransactionCount")
    assert nonce_call[0].lower() == BSC_GAS.lower() and nonce_call[1] == "pending"
    assert node.methods().count("eth_getTransactionReceipt") == 3
    assert slept.asked == [3, 3]


def test_a_bnb_chain_collection_sends_the_whole_balance_as_a_bep20_transfer() -> None:
    sent: list[str] = []
    expected = sign.sign_legacy_transaction(
        KEY,
        nonce=0,
        gas_price=10**8,
        gas_limit=72_000,
        to=sign.evm_address_bytes(BSC_USDT_CONTRACT),
        value=0,
        data=sign.erc20_transfer_data(sign.evm_address_bytes(BSC_DEST), 9 * 10**18),
        chain_id=56,
    )
    node = _ready_node(
        eth_sendRawTransaction=lambda params: sent.append(params[0]) or expected.tx_hash,
        eth_getTransactionReceipt={"status": "0x1"},
    )
    chain = _bsc(node)
    chain.prepare()

    txid = chain.collect(KEY, BSC_ADDR, BSC_DEST, 9 * 10**18, 72_000)

    assert txid == expected.tx_hash
    assert sent == ["0x" + expected.raw.hex()]


def _echo(params: list[Any]) -> str:
    """A node that accepts a transaction answers its hash."""
    return "0x" + keccak256(bytes.fromhex(params[0][2:])).hex()


def test_a_bnb_chain_transaction_that_reverts_is_not_confirmed_and_names_its_id() -> None:
    node = _ready_node(
        eth_sendRawTransaction=_echo,
        eth_getTransactionReceipt={"status": "0x0"},
    )
    chain = _bsc(node)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed) as raised:
        chain.collect(KEY, BSC_ADDR, BSC_DEST, 5, 72_000)

    assert raised.value.txid.startswith("0x")
    assert "failed" in str(raised.value)


def test_a_bnb_chain_transaction_never_seen_is_not_confirmed_after_the_wait() -> None:
    node = _ready_node(eth_sendRawTransaction=_echo, eth_getTransactionReceipt=None)
    slept = Slept()
    chain = _bsc(node, slept, poll_seconds=3, wait_seconds=9)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed, match="9 seconds"):
        chain.collect(KEY, BSC_ADDR, BSC_DEST, 5, 72_000)

    assert node.methods().count("eth_getTransactionReceipt") == 4  # at 0, 3, 6 and 9 seconds
    assert slept.asked == [3, 3, 3]


def test_a_bnb_chain_node_that_refuses_the_transaction_means_nothing_was_sent() -> None:
    node = _ready_node(eth_sendRawTransaction=RpcError(-32000, "insufficient funds for gas"))
    chain = _bsc(node)
    chain.prepare()

    with pytest.raises(chains.SendRefused, match="insufficient funds"):
        chain.collect(KEY, BSC_ADDR, BSC_DEST, 5, 72_000)

    assert "eth_getTransactionReceipt" not in node.methods()


def test_a_bnb_chain_node_that_answers_another_hash_is_not_trusted() -> None:
    node = _ready_node(eth_sendRawTransaction=lambda params: "0x" + "ab" * 32)
    chain = _bsc(node)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed, match="another"):
        chain.collect(KEY, BSC_ADDR, BSC_DEST, 5, 72_000)


def test_a_bnb_chain_failure_names_the_method_and_never_the_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="the key secret-token is wrong")

    chain = chains.BscChain(
        "https://rpc.example/bsc/secret-token", transport=httpx.MockTransport(handler)
    )

    with pytest.raises(chains.ChainReadError) as raised:
        chain.prepare()

    text = str(raised.value)
    assert "eth_chainId" in text and "503" in text
    assert "secret-token" not in text and "rpc.example" not in text


def test_a_bnb_chain_connection_failure_is_a_failed_read_without_the_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("could not reach https://rpc.example/bsc/secret-token")

    chain = chains.BscChain(
        "https://rpc.example/bsc/secret-token", transport=httpx.MockTransport(handler)
    )

    with pytest.raises(chains.ChainReadError) as raised:
        chain.prepare()

    assert "ConnectError" in str(raised.value)
    assert "secret-token" not in str(raised.value)
    assert raised.value.__context__ is None


# --- TRON -----------------------------------------------------------------------------------

TRON_BLOCK = {
    "blockID": "0000000005494d03cb9ef65f80500da1d960e8ecc8f69d21a81cb03958845e82",
    "block_header": {"raw_data": {"number": 88689923, "timestamp": 1796744337000}},
}
TRON_REF = {
    "ref_block_bytes": bytes.fromhex("4d03"),
    "ref_block_hash": bytes.fromhex("cb9ef65f80500da1"),
    "expiration": 1796744337000 + 60_000,
    "timestamp": 1796744337000,
}
PARAMETERS = {
    "chainParameter": [
        {"key": "getEnergyFee", "value": 100},
        {"key": "getTransactionFee", "value": 1000},
        {"key": "getCreateAccountFee", "value": 100_000},
        {"key": "getCreateNewAccountFeeInSystemContract", "value": 1_000_000},
        {"key": "getAllowAdaptiveEnergy"},
    ]
}


def _hex21(address: str) -> str:
    return sign.tron_address_bytes(address).hex()


class FakeGrid:
    """TronGrid: ``answers`` maps a path to a body, or to a function of the request's JSON
    that returns one. Every request is recorded with its headers."""

    def __init__(self, **answers: Any) -> None:
        self.answers = {"/wallet/" + name: value for name, value in answers.items()}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.url.path, body))
        self.headers.append(request.headers)
        answer = self.answers[request.url.path]
        result = answer(body) if callable(answer) else answer
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json=result)

    def paths(self) -> list[str]:
        return [path.removeprefix("/wallet/") for path, _ in self.calls]


def _ready_grid(**extra: Any) -> FakeGrid:
    answers: dict[str, Any] = {
        "getchainparameters": PARAMETERS,
        "getnowblock": TRON_BLOCK,
        "getaccount": {},
        "getaccountresource": {"freeNetLimit": 600},
        "triggerconstantcontract": lambda body: (
            {"result": {"result": True}, "constant_result": ["00" * 32], "energy_used": 65_000}
            if body["function_selector"] == "transfer(address,uint256)"
            else {"result": {"result": True}, "constant_result": ["00" * 32]}
        ),
        "gettransactioninfobyid": {},
    }
    answers.update(extra)
    return FakeGrid(**answers)


def _tron(
    grid: FakeGrid, sleep: Slept | None = None, api_key: str | None = None, **options: Any
) -> chains.TronChain:
    options.setdefault("request_interval_seconds", 0.0)
    return chains.TronChain(
        "https://grid.example",
        api_key=api_key,
        transport=httpx.MockTransport(grid),
        sleep=sleep or Slept(),
        **options,
    )


def _size(raw: bytes) -> int:
    """The bandwidth a transaction takes: its serialized size and the room TRON keeps for the
    result."""
    return len(sign.sign_tron(1, raw).transaction) + chains.MAX_RESULT_BYTES


def _trc20_raw(fee_limit: int, amount: int = 4_000_000) -> bytes:
    return sign.tron_trc20_transfer(
        TRON_ADDR,
        TRON_USDT_CONTRACT,
        TRON_DEST,
        amount,
        fee_limit,
        ref_block_bytes=b"\x00\x00",
        ref_block_hash=b"\x00" * 8,
        expiration=1796744337000 + 60_000,
        timestamp=1796744337000,
    )


def _trx_raw(amount: int) -> bytes:
    return sign.tron_trx_transfer(
        TRON_GAS,
        TRON_ADDR,
        amount,
        ref_block_bytes=b"\x00\x00",
        ref_block_hash=b"\x00" * 8,
        expiration=1796744337000 + 60_000,
        timestamp=1796744337000,
    )


def test_tron_fees_are_read_from_the_chain_and_a_missing_one_is_a_failed_read() -> None:
    grid = _ready_grid(
        getchainparameters={"chainParameter": [{"key": "getTransactionFee", "value": 1000}]}
    )
    chain = _tron(grid)

    with pytest.raises(chains.ChainReadError, match="getEnergyFee"):
        chain.prepare()


def test_tron_reads_the_usdt_and_trx_balances_and_whether_the_address_is_active() -> None:
    grid = _ready_grid(
        getaccount={"balance": 2_500_000},
        triggerconstantcontract=lambda body: {
            "result": {"result": True},
            "constant_result": ["00" * 28 + "004c4b40"],
        },
    )
    chain = _tron(grid)
    chain.prepare()

    reading = chain.read(TRON_ADDR)

    assert (reading.usdt, reading.native, reading.activated) == (5_000_000, 2_500_000, True)
    balance_call = next(b for p, b in grid.calls if p.endswith("triggerconstantcontract"))
    assert balance_call == {
        "owner_address": _hex21(TRON_ADDR),
        "contract_address": _hex21(TRON_USDT_CONTRACT),
        "function_selector": "balanceOf(address)",
        "parameter": "00" * 12 + _hex21(TRON_ADDR)[2:],
        "visible": False,
    }
    account_call = next(b for p, b in grid.calls if p.endswith("getaccount"))
    assert account_call == {"address": _hex21(TRON_ADDR), "visible": False}


def test_a_tron_address_that_only_received_tokens_is_not_active_and_holds_no_trx() -> None:
    chain = _tron(_ready_grid(getaccount={}))
    chain.prepare()

    reading = chain.read(TRON_ADDR)

    assert (reading.native, reading.activated) == (0, False)


def test_the_tron_estimate_for_an_inactive_address_includes_its_activation() -> None:
    grid = _ready_grid()
    chain = _tron(grid)
    chain.prepare()
    reading = chains.Reading(usdt=4_000_000, native=0, activated=False)

    estimate = chain.estimate(TRON_ADDR, TRON_DEST, reading)

    energy_fee, tx_fee = 100, 1000
    limit = 65_000 * energy_fee * 12 // 10
    size = _size(_trc20_raw(limit))
    topup = limit + size * tx_fee  # everything the transfer may burn
    own = _size(_trx_raw(topup)) * tx_fee
    activation = 1_000_000 + 100_000
    assert estimate.limit == limit
    assert estimate.topup == topup
    assert estimate.cost == 65_000 * energy_fee + size * tx_fee + own + activation
    assert estimate.spend == estimate.topup + own + activation
    energy_call = next(
        b
        for p, b in grid.calls
        if p.endswith("triggerconstantcontract") and b["function_selector"].startswith("transfer")
    )
    assert energy_call["owner_address"] == _hex21(TRON_ADDR)
    assert energy_call["parameter"] == (
        "00" * 12 + _hex21(TRON_DEST)[2:] + (4_000_000).to_bytes(32, "big").hex()
    )


def test_the_tron_estimate_counts_the_free_resources_the_address_has_and_the_trx_it_holds() -> None:
    grid = _ready_grid(
        getaccountresource={
            "freeNetLimit": 600,
            "freeNetUsed": 100,
            "EnergyLimit": 20_000,
            "EnergyUsed": 5_000,
        }
    )
    chain = _tron(grid)
    chain.prepare()
    limit = 65_000 * 100 * 12 // 10
    size = _size(_trc20_raw(limit))
    held = limit + size * 1000 - 10  # ten sun short of what it may burn
    reading = chains.Reading(usdt=4_000_000, native=held, activated=True)

    estimate = chain.estimate(TRON_ADDR, TRON_DEST, reading)

    own = _size(_trx_raw(10)) * 1000
    assert estimate.topup == 10
    assert estimate.cost == (65_000 - 15_000) * 100 + 0 + own  # free bandwidth covers the size
    assert estimate.spend == 10 + own


def test_the_tron_estimate_wants_nothing_when_the_address_holds_enough_trx() -> None:
    chain = _tron(_ready_grid())
    chain.prepare()
    plenty = chains.Reading(usdt=4_000_000, native=50_000_000, activated=True)

    estimate = chain.estimate(TRON_ADDR, TRON_DEST, plenty)

    assert estimate.topup == 0 and estimate.spend == 0
    assert estimate.cost == 65_000 * 100  # the account's free bandwidth covers the transfer


def test_a_tron_transfer_that_would_not_run_is_a_failed_read() -> None:
    grid = _ready_grid(
        triggerconstantcontract=lambda body: {
            "result": {"result": True},
            "constant_result": ["08c379a0"],
            "transaction": {"ret": [{"ret": "FAILED", "contractRet": "REVERT"}]},
        }
    )
    chain = _tron(grid)
    chain.prepare()

    with pytest.raises(chains.ChainReadError, match="REVERT"):
        chain.estimate(TRON_ADDR, TRON_DEST, chains.Reading(usdt=1, native=0, activated=False))


def _broadcast_ok(sent: list[str], txid: str | None = None) -> Callable[[dict[str, Any]], Any]:
    def answer(body: dict[str, Any]) -> dict[str, Any]:
        sent.append(body["transaction"])
        raw_data = bytes.fromhex(body["transaction"])
        return {"result": True, "txid": txid or _txid_of(raw_data)}

    return answer


def _txid_of(transaction: bytes) -> str:
    assert transaction[0] == 0x0A
    length, offset = 0, 1
    shift = 0
    while True:
        byte = transaction[offset]
        length |= (byte & 0x7F) << shift
        offset += 1
        shift += 7
        if not byte & 0x80:
            break
    return hashlib.sha256(transaction[offset : offset + length]).hexdigest()


def test_a_trx_top_up_is_built_signed_and_broadcast_locally_then_waited_for() -> None:
    sent: list[str] = []
    infos = iter([{}, {}, {"blockNumber": 88689930, "receipt": {"net_usage": 267}}])
    grid = _ready_grid(
        broadcasthex=_broadcast_ok(sent), gettransactioninfobyid=lambda body: next(infos)
    )
    slept = Slept()
    chain = _tron(grid, slept, poll_seconds=3)
    chain.prepare()
    raw = sign.tron_trx_transfer(TRON_GAS, TRON_ADDR, 8_000_000, **TRON_REF)
    expected = sign.sign_tron(GAS_KEY, raw)

    txid = chain.top_up(GAS_KEY, TRON_GAS, TRON_ADDR, 8_000_000)

    assert txid == expected.txid
    assert sent == [expected.transaction.hex()]
    info_calls = [b for p, b in grid.calls if p.endswith("gettransactioninfobyid")]
    assert info_calls == [{"value": expected.txid}] * 3
    assert slept.asked[-2:] == [3, 3]


def test_a_trc20_collection_is_signed_with_the_fee_limit_and_needs_a_success_receipt() -> None:
    sent: list[str] = []
    grid = _ready_grid(
        broadcasthex=_broadcast_ok(sent),
        gettransactioninfobyid={"blockNumber": 1, "receipt": {"result": "SUCCESS"}},
    )
    chain = _tron(grid)
    chain.prepare()
    raw = sign.tron_trc20_transfer(
        TRON_ADDR, TRON_USDT_CONTRACT, TRON_DEST, 4_000_000, 7_800_000, **TRON_REF
    )
    expected = sign.sign_tron(KEY, raw)

    txid = chain.collect(KEY, TRON_ADDR, TRON_DEST, 4_000_000, 7_800_000)

    assert txid == expected.txid
    assert sent == [expected.transaction.hex()]
    assert grid.paths().index("getnowblock") < grid.paths().index("broadcasthex")


@pytest.mark.parametrize("result", ["REVERT", "OUT_OF_ENERGY", "FAILED"])
def test_a_trc20_collection_that_ends_in_anything_but_success_is_not_confirmed(
    result: str,
) -> None:
    grid = _ready_grid(
        broadcasthex=_broadcast_ok([]),
        gettransactioninfobyid={"blockNumber": 1, "receipt": {"result": result}},
    )
    chain = _tron(grid)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed) as raised:
        chain.collect(KEY, TRON_ADDR, TRON_DEST, 4_000_000, 7_800_000)

    assert result in str(raised.value) and len(raised.value.txid) == 64


def test_a_trc20_collection_that_names_no_result_is_not_confirmed() -> None:
    grid = _ready_grid(
        broadcasthex=_broadcast_ok([]), gettransactioninfobyid={"blockNumber": 1, "receipt": {}}
    )
    chain = _tron(grid)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed, match="result"):
        chain.collect(KEY, TRON_ADDR, TRON_DEST, 4_000_000, 7_800_000)


def test_a_tron_top_up_that_failed_on_chain_is_not_confirmed() -> None:
    grid = _ready_grid(
        broadcasthex=_broadcast_ok([]),
        gettransactioninfobyid={"blockNumber": 1, "result": "FAILED", "resMessage": "4f"},
    )
    chain = _tron(grid)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed, match="FAILED"):
        chain.top_up(GAS_KEY, TRON_GAS, TRON_ADDR, 8_000_000)


def test_a_tron_transaction_never_seen_is_not_confirmed_after_the_wait() -> None:
    grid = _ready_grid(broadcasthex=_broadcast_ok([]))
    slept = Slept()
    chain = _tron(grid, slept, poll_seconds=3, wait_seconds=6)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed, match="6 seconds"):
        chain.top_up(GAS_KEY, TRON_GAS, TRON_ADDR, 8_000_000)

    assert grid.paths().count("gettransactioninfobyid") == 3


def test_a_refused_tron_broadcast_means_nothing_was_sent() -> None:
    grid = _ready_grid(
        broadcasthex={"code": "SIGERROR", "message": "5369676e6174757265206572726f72"}
    )
    chain = _tron(grid)
    chain.prepare()

    with pytest.raises(chains.SendRefused, match="SIGERROR.*Signature error"):
        chain.top_up(GAS_KEY, TRON_GAS, TRON_ADDR, 8_000_000)

    assert "gettransactioninfobyid" not in grid.paths()


def test_a_tron_node_that_answers_another_id_is_not_trusted() -> None:
    grid = _ready_grid(broadcasthex=_broadcast_ok([], txid="ab" * 32))
    chain = _tron(grid)
    chain.prepare()

    with pytest.raises(chains.NotConfirmed, match="another"):
        chain.top_up(GAS_KEY, TRON_GAS, TRON_ADDR, 8_000_000)


def test_the_tron_key_is_sent_as_a_header_when_set_and_never_otherwise() -> None:
    grid = _ready_grid()
    _tron(grid, api_key="grid-secret").prepare()
    without = _ready_grid()
    _tron(without).prepare()

    assert all(h["TRON-PRO-API-KEY"] == "grid-secret" for h in grid.headers)
    assert all("TRON-PRO-API-KEY" not in h for h in without.headers)


def test_a_tron_failure_names_the_path_and_status_and_never_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key grid-secret")

    chain = chains.TronChain(
        "https://grid.example", api_key="grid-secret", transport=httpx.MockTransport(handler)
    )

    with pytest.raises(chains.ChainReadError) as raised:
        chain.prepare()

    assert "getchainparameters" in str(raised.value) and "401" in str(raised.value)
    assert "grid-secret" not in str(raised.value)


def test_a_tron_429_is_waited_out_and_asked_again_with_a_doubled_pause() -> None:
    answers = iter([429, 429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(answers)
        return httpx.Response(status, json=PARAMETERS if status == 200 else {})

    slept = Slept()
    chain = chains.TronChain(
        "https://grid.example",
        transport=httpx.MockTransport(handler),
        sleep=slept,
        retry_pause_seconds=2.0,
        request_interval_seconds=0.0,
    )

    chain.prepare()

    assert slept.asked == [2.0, 4.0]


def test_a_tron_429_that_never_stops_is_a_failed_read() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={})

    chain = chains.TronChain(
        "https://grid.example",
        transport=httpx.MockTransport(handler),
        sleep=Slept(),
        retries=2,
        request_interval_seconds=0.0,
    )

    with pytest.raises(chains.ChainReadError, match="429"):
        chain.prepare()


def test_tron_requests_are_spaced() -> None:
    slept = Slept()
    grid = _ready_grid()
    chain = _tron(grid, slept, request_interval_seconds=0.25)

    chain.prepare()
    chain.native_balance(TRON_GAS)

    assert slept.asked == [0.25]  # the first request of the run is not delayed
