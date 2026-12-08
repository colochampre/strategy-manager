"""BNB Chain and TRON, as the owner's home collection script reads and writes them
(paid-plans PP.5f, D26).

``BscChain`` talks JSON-RPC to a public BNB Chain endpoint and ``TronChain`` talks to TronGrid.
Both answer the same few questions, so the script that plans and runs a collection does not
care which it is holding:

* ``prepare``: the reads every estimate needs (BNB Chain's chain id and gas price, TRON's fee
  schedule). Nothing is signed before they succeeded.
* ``read``: an address's USDT and native balances, in base units.
* ``estimate``: what collecting an address costs, how much native coin the gas address must
  send it, and the allowance its transfer is signed with.
* ``top_up`` and ``collect``: build, sign LOCALLY (``collection_signing``), send and wait for
  the confirmation. Nothing a node built is ever signed; a node only answers reads and carries
  the signed bytes out.

Failures are three, and the script tells them apart: ``ChainReadError`` (a read failed, nothing
was sent), ``SendRefused`` (the node refused the transaction, so it is not on the chain) and
``NotConfirmed`` (the transaction may be on the chain: it names its id, and the script says so
instead of retrying). No message here carries a URL, a key or a response body beyond a short
error text: the TronGrid key travels in a header, and a BNB Chain endpoint may carry one in its
path.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, TypedDict

import httpx
from collection_signing import (
    erc20_transfer_data,
    evm_address_bytes,
    sign_legacy_transaction,
    sign_tron,
    tron_address_bytes,
    tron_trc20_transfer,
    tron_trx_transfer,
)

from strategy_manager.billing.domain.transfers import BSC_USDT_CONTRACT, TRON_USDT_CONTRACT

#: TRON keeps this much room in a transaction's bandwidth for its result.
MAX_RESULT_BYTES: Final = 64
BSC_CHAIN_ID: Final = 56
#: A plain transfer of the native coin to an account without code.
NATIVE_TRANSFER_GAS: Final = 21_000
#: What an execution may use beyond its estimate, as a fraction: 12 / 10.
HEADROOM_NUMERATOR, HEADROOM_DENOMINATOR = 12, 10
_MESSAGE_LIMIT = 200
_HEX = re.compile(r"0x[0-9a-fA-F]+")


class ChainReadError(Exception):
    """A read failed. Nothing was sent."""


class SendRefused(Exception):
    """The node refused the transaction: it is not on the chain."""


class NotConfirmed(Exception):
    """The transaction may be on the chain and did not confirm, or confirmed as failed.
    ``txid`` is its id, so the owner can look at it."""

    def __init__(self, message: str, txid: str) -> None:
        super().__init__(message)
        self.txid = txid


@dataclass(frozen=True, slots=True)
class Reading:
    """An address's balances in base units. ``activated`` matters on TRON only: an address that
    only ever received tokens does not exist as an account until it receives TRX."""

    usdt: int
    native: int
    activated: bool = True


@dataclass(frozen=True, slots=True)
class Estimate:
    """What collecting one address takes, in the native coin's base units.

    ``cost`` is what is expected to be burned or paid; ``topup`` is what the gas address sends
    the address, which covers the most its transfer may use and so is more than ``cost``;
    ``spend`` is everything the gas address pays for it; ``limit`` is the allowance the
    transfer is signed with (BNB Chain's gas limit, TRON's fee limit in sun)."""

    cost: int
    topup: int
    spend: int
    limit: int


class _Json:
    """JSON over HTTP POST with the failures turned into ``ChainReadError``: the message names
    what was asked and the status or the kind of failure, never the URL or the key."""

    def __init__(
        self,
        transport: httpx.BaseTransport | None,
        headers: dict[str, str],
        sleep: Callable[[float], None],
        request_interval_seconds: float,
        retry_pause_seconds: float,
        retries: int,
        timeout_seconds: float,
    ) -> None:
        self._transport = transport
        self._headers = headers
        self._sleep = sleep
        self._interval = request_interval_seconds
        self._retry_pause = retry_pause_seconds
        self._retries = retries
        self._timeout = timeout_seconds
        self._requested = False

    def post(self, url: str, what: str, payload: dict[str, Any]) -> Any:
        response: httpx.Response | None = None
        for attempt in range(self._retries + 1):
            if self._requested and self._interval:
                self._sleep(self._interval)
            self._requested = True
            # The raise sits outside each ``except``: raised inside it, the library's error
            # would stay in ``__context__``, and its message names the URL.
            failure: str | None = None
            response = None
            try:
                with httpx.Client(
                    transport=self._transport, headers=self._headers, timeout=self._timeout
                ) as http:
                    response = http.post(url, json=payload)
            except httpx.HTTPError as error:
                failure = type(error).__name__
            if response is None:
                raise ChainReadError(f"{what}: the request failed ({failure})")
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS or attempt == self._retries:
                break
            self._sleep(self._retry_pause * 2**attempt)
        assert response is not None
        if response.status_code != httpx.codes.OK:
            raise ChainReadError(f"{what}: HTTP {response.status_code}")
        body: Any = None
        readable = True
        try:
            body = response.json()
        except ValueError:
            readable = False
        if not readable:
            raise ChainReadError(f"{what}: the answer is not JSON")
        return body


def _hex_int(value: object, what: str) -> int:
    if isinstance(value, str) and _HEX.fullmatch(value):
        return int(value, 16)
    raise ChainReadError(f"{what} cannot be read")


def _wait_attempts(wait_seconds: float, poll_seconds: float) -> int:
    return int(wait_seconds // poll_seconds) + 1


# --- BNB Chain ------------------------------------------------------------------------------


class _RpcError(ChainReadError):
    """The node answered a JSON-RPC error."""


class BscChain:
    native_symbol = "BNB"
    native_decimals = 18
    usdt_decimals = 18

    def __init__(
        self,
        rpc_url: str,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = 3.0,
        wait_seconds: float = 120.0,
        request_interval_seconds: float = 0.0,
        retry_pause_seconds: float = 2.0,
        retries: int = 3,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._url = rpc_url
        self._http = _Json(
            transport, {}, sleep, request_interval_seconds, retry_pause_seconds, retries,
            timeout_seconds,
        )
        self._sleep = sleep
        self._poll = poll_seconds
        self._wait = wait_seconds
        self._calls = 0
        self._gas_price: int | None = None

    def _call(self, method: str, params: list[Any]) -> Any:
        self._calls += 1
        body = self._http.post(
            self._url,
            f"BNB Chain {method}",
            {"jsonrpc": "2.0", "id": self._calls, "method": method, "params": params},
        )
        if not isinstance(body, dict):
            raise ChainReadError(f"BNB Chain {method}: the answer is not an object")
        error = body.get("error")
        if error is not None:
            code, message = (None, None)
            if isinstance(error, dict):
                code, message = error.get("code"), error.get("message")
            raise _RpcError(
                f"BNB Chain {method}: JSON-RPC error {code}: {str(message)[:_MESSAGE_LIMIT]}"
            )
        return body.get("result")

    def prepare(self) -> None:
        if _hex_int(self._call("eth_chainId", []), "BNB Chain's chain id") != BSC_CHAIN_ID:
            raise ChainReadError(f"BNB Chain: the endpoint is not chain {BSC_CHAIN_ID}")
        self._gas_price = _hex_int(self._call("eth_gasPrice", []), "BNB Chain's gas price")

    def native_balance(self, address: str) -> int:
        return _hex_int(self._call("eth_getBalance", [address, "latest"]), "a BNB balance")

    def read(self, address: str) -> Reading:
        data = "0x70a08231" + "00" * 12 + address[2:].lower()
        usdt = _hex_int(
            self._call("eth_call", [{"to": BSC_USDT_CONTRACT, "data": data}, "latest"]),
            "a USDT balance",
        )
        return Reading(usdt=usdt, native=self.native_balance(address))

    def estimate(self, address: str, destination: str, reading: Reading) -> Estimate:
        assert self._gas_price is not None, "prepare() first"
        data = erc20_transfer_data(evm_address_bytes(destination), reading.usdt)
        used = _hex_int(
            self._call(
                "eth_estimateGas",
                [{"from": address, "to": BSC_USDT_CONTRACT, "data": "0x" + data.hex()}],
            ),
            "a gas estimate",
        )
        limit = used * HEADROOM_NUMERATOR // HEADROOM_DENOMINATOR
        topup = max(0, limit * self._gas_price - reading.native)
        own = NATIVE_TRANSFER_GAS * self._gas_price if topup else 0
        return Estimate(
            cost=used * self._gas_price + own, topup=topup, spend=topup + own, limit=limit
        )

    def top_up(self, key: int, gas_address: str, address: str, amount: int) -> str:
        assert self._gas_price is not None, "prepare() first"
        nonce = _hex_int(
            self._call("eth_getTransactionCount", [gas_address, "pending"]), "a nonce"
        )
        signed = sign_legacy_transaction(
            key,
            nonce=nonce,
            gas_price=self._gas_price,
            gas_limit=NATIVE_TRANSFER_GAS,
            to=evm_address_bytes(address),
            value=amount,
            data=b"",
            chain_id=BSC_CHAIN_ID,
        )
        return self._send(signed.raw, signed.tx_hash)

    def collect(self, key: int, address: str, destination: str, amount: int, limit: int) -> str:
        assert self._gas_price is not None, "prepare() first"
        nonce = _hex_int(self._call("eth_getTransactionCount", [address, "pending"]), "a nonce")
        signed = sign_legacy_transaction(
            key,
            nonce=nonce,
            gas_price=self._gas_price,
            gas_limit=limit,
            to=evm_address_bytes(BSC_USDT_CONTRACT),
            value=0,
            data=erc20_transfer_data(evm_address_bytes(destination), amount),
            chain_id=BSC_CHAIN_ID,
        )
        return self._send(signed.raw, signed.tx_hash)

    def _send(self, raw: bytes, tx_hash: str) -> str:
        refused: str | None = None
        unknown: str | None = None
        answered: Any = None
        try:
            answered = self._call("eth_sendRawTransaction", ["0x" + raw.hex()])
        except _RpcError as error:
            refused = str(error)
        except ChainReadError as error:
            unknown = str(error)
        if refused is not None:
            raise SendRefused(refused)
        if unknown is not None:
            raise NotConfirmed(f"{unknown}; the transaction may have been sent", tx_hash)
        if not isinstance(answered, str) or answered.lower() != tx_hash.lower():
            raise NotConfirmed("the node answered another transaction hash", tx_hash)
        self._confirm(tx_hash)
        return tx_hash

    def _confirm(self, tx_hash: str) -> None:
        attempts = _wait_attempts(self._wait, self._poll)
        for attempt in range(attempts):
            if attempt:
                self._sleep(self._poll)
            receipt: Any = None
            try:
                receipt = self._call("eth_getTransactionReceipt", [tx_hash])
            except ChainReadError:
                continue
            if not isinstance(receipt, dict):
                continue
            if receipt.get("status") == "0x1":
                return
            raise NotConfirmed("the transaction failed on the chain", tx_hash)
        raise NotConfirmed(
            f"the transaction was not confirmed within {int(self._wait)} seconds", tx_hash
        )


# --- TRON -----------------------------------------------------------------------------------

_TRON_PARAMETERS = (
    "getEnergyFee",
    "getTransactionFee",
    "getCreateAccountFee",
    "getCreateNewAccountFeeInSystemContract",
)
_BLOCK_VALIDITY_MS = 60_000
class _Reference(TypedDict):
    ref_block_bytes: bytes
    ref_block_hash: bytes
    expiration: int
    timestamp: int


#: A transaction's size does not depend on which block it names, but on how long its two
#: timestamps are as varints: these are as long as today's (41 bits, until 2039).
_SIZING_REF: Final[_Reference] = {
    "ref_block_bytes": b"\x00\x00",
    "ref_block_hash": b"\x00" * 8,
    "expiration": 1_800_000_000_000 + _BLOCK_VALIDITY_MS,
    "timestamp": 1_800_000_000_000,
}


@dataclass(frozen=True, slots=True)
class _TronFees:
    energy: int  #: sun burned per unit of energy
    bandwidth: int  #: sun burned per byte of bandwidth
    activation: int  #: what creating an account costs the sender: both fees the chain lists


class TronChain:
    native_symbol = "TRX"
    native_decimals = 6
    usdt_decimals = 6

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = 3.0,
        wait_seconds: float = 180.0,
        request_interval_seconds: float = 0.25,
        retry_pause_seconds: float = 2.0,
        retries: int = 3,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._base = base_url.rstrip("/")
        headers = {"TRON-PRO-API-KEY": api_key} if api_key else {}
        self._http = _Json(
            transport, headers, sleep, request_interval_seconds, retry_pause_seconds, retries,
            timeout_seconds,
        )
        self._sleep = sleep
        self._poll = poll_seconds
        self._wait = wait_seconds
        self._fees: _TronFees | None = None

    def _post(self, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = self._http.post(f"{self._base}/wallet/{path}", f"TronGrid {path}", payload or {})
        if not isinstance(body, dict):
            raise ChainReadError(f"TronGrid {path}: the answer is not an object")
        return body

    def prepare(self) -> None:
        listed = self._post("getchainparameters").get("chainParameter")
        if not isinstance(listed, list):
            raise ChainReadError("TronGrid getchainparameters: no fee schedule")
        values: dict[str, int] = {}
        for entry in listed:
            if isinstance(entry, dict) and isinstance(entry.get("key"), str):
                value = entry.get("value", 0)
                values[entry["key"]] = value if isinstance(value, int) else 0
        for name in _TRON_PARAMETERS:
            if name not in values:
                raise ChainReadError(f"TronGrid getchainparameters: {name} is missing")
        if values["getEnergyFee"] <= 0 or values["getTransactionFee"] <= 0:
            raise ChainReadError("TronGrid getchainparameters: a price is not positive")
        self._fees = _TronFees(
            energy=values["getEnergyFee"],
            bandwidth=values["getTransactionFee"],
            activation=values["getCreateAccountFee"]
            + values["getCreateNewAccountFeeInSystemContract"],
        )

    def _account(self, address: str) -> dict[str, Any]:
        return self._post(
            "getaccount", {"address": tron_address_bytes(address).hex(), "visible": False}
        )

    def native_balance(self, address: str) -> int:
        balance = self._account(address).get("balance", 0)
        if not isinstance(balance, int) or isinstance(balance, bool) or balance < 0:
            raise ChainReadError("TronGrid getaccount: a balance cannot be read")
        return balance

    def _constant(
        self, owner: str, selector: str, parameter: str, what: str
    ) -> dict[str, Any]:
        body = self._post(
            "triggerconstantcontract",
            {
                "owner_address": tron_address_bytes(owner).hex(),
                "contract_address": tron_address_bytes(TRON_USDT_CONTRACT).hex(),
                "function_selector": selector,
                "parameter": parameter,
                "visible": False,
            },
        )
        result = body.get("result")
        if not isinstance(result, dict) or result.get("result") is not True:
            raise ChainReadError(f"TronGrid triggerconstantcontract: {what} did not run")
        returned = body.get("transaction")
        rets = returned.get("ret") if isinstance(returned, dict) else None
        outcome = None
        if isinstance(rets, list) and rets and isinstance(rets[0], dict):
            outcome = rets[0].get("contractRet")
        if outcome not in (None, "SUCCESS"):
            raise ChainReadError(f"TronGrid triggerconstantcontract: {what} ends in {outcome}")
        return body

    def read(self, address: str) -> Reading:
        word = "00" * 12 + tron_address_bytes(address).hex()[2:]
        body = self._constant(address, "balanceOf(address)", word, "the balance read")
        results = body.get("constant_result")
        if not (
            isinstance(results, list)
            and results
            and isinstance(results[0], str)
            and re.fullmatch(r"[0-9a-fA-F]{64}", results[0])
        ):
            raise ChainReadError("TronGrid triggerconstantcontract: a USDT balance cannot be read")
        account = self._account(address)
        native = account.get("balance", 0)
        if not isinstance(native, int) or isinstance(native, bool) or native < 0:
            raise ChainReadError("TronGrid getaccount: a balance cannot be read")
        return Reading(usdt=int(results[0], 16), native=native, activated=bool(account))

    def _free(self, address: str) -> tuple[int, int]:
        """The bandwidth and the energy the account can use without burning TRX."""
        body = self._post(
            "getaccountresource", {"address": tron_address_bytes(address).hex(), "visible": False}
        )

        def number(name: str) -> int:
            value = body.get(name, 0)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ChainReadError(f"TronGrid getaccountresource: {name} cannot be read")
            return value

        bandwidth = (
            number("freeNetLimit") - number("freeNetUsed") + number("NetLimit") - number("NetUsed")
        )
        energy = number("EnergyLimit") - number("EnergyUsed")
        return max(0, bandwidth), max(0, energy)

    def estimate(self, address: str, destination: str, reading: Reading) -> Estimate:
        assert self._fees is not None, "prepare() first"
        fees = self._fees
        parameter = (
            "00" * 12
            + tron_address_bytes(destination).hex()[2:]
            + reading.usdt.to_bytes(32, "big").hex()
        )
        body = self._constant(address, "transfer(address,uint256)", parameter, "the transfer")
        energy = body.get("energy_used")
        if not isinstance(energy, int) or isinstance(energy, bool) or energy <= 0:
            raise ChainReadError("TronGrid triggerconstantcontract: the energy cannot be read")
        # Free resources exist only for an account that exists.
        free_bandwidth, free_energy = self._free(address) if reading.activated else (0, 0)
        limit = energy * fees.energy * HEADROOM_NUMERATOR // HEADROOM_DENOMINATOR
        size = _bandwidth_bytes(
            tron_trc20_transfer(
                address, TRON_USDT_CONTRACT, destination, reading.usdt, limit, **_SIZING_REF
            )
        )
        # Everything the transfer may burn is what the address must hold; what it is expected
        # to burn, which the free resources reduce, is what the collection costs.
        topup = max(0, limit + size * fees.bandwidth - reading.native)
        own = 0
        activation = 0
        if topup:
            # An address is 21 bytes whoever it is, so the sender need not be known here.
            own = (
                _bandwidth_bytes(tron_trx_transfer(address, address, topup, **_SIZING_REF))
                * fees.bandwidth
            )
            activation = 0 if reading.activated else fees.activation
        energy_cost = max(0, energy - free_energy) * fees.energy
        bandwidth_cost = 0 if size <= free_bandwidth else size * fees.bandwidth
        return Estimate(
            cost=energy_cost + bandwidth_cost + own + activation,
            topup=topup,
            spend=topup + own + activation,
            limit=limit,
        )

    def _reference(self) -> _Reference:
        """The reference block and the validity window of a transaction, from the newest block."""
        block = self._post("getnowblock")
        try:
            header = block["block_header"]["raw_data"]
            number, stamp = header["number"], header["timestamp"]
            block_id = bytes.fromhex(block["blockID"])
            usable = (
                isinstance(number, int)
                and isinstance(stamp, int)
                and len(block_id) == 32
                and number >= 0
            )
        except (KeyError, TypeError, ValueError):
            usable = False
        if not usable:
            raise ChainReadError("TronGrid getnowblock: the newest block cannot be read")
        return {
            "ref_block_bytes": number.to_bytes(8, "big")[6:8],
            "ref_block_hash": block_id[8:16],
            "expiration": stamp + _BLOCK_VALIDITY_MS,
            "timestamp": stamp,
        }

    def top_up(self, key: int, gas_address: str, address: str, amount: int) -> str:
        raw = tron_trx_transfer(gas_address, address, amount, **self._reference())
        return self._send(key, raw, trigger=False)

    def collect(self, key: int, address: str, destination: str, amount: int, limit: int) -> str:
        raw = tron_trc20_transfer(
            address, TRON_USDT_CONTRACT, destination, amount, limit, **self._reference()
        )
        return self._send(key, raw, trigger=True)

    def _send(self, key: int, raw: bytes, trigger: bool) -> str:
        signed = sign_tron(key, raw)
        refused: str | None = None
        unknown: str | None = None
        answer: dict[str, Any] = {}
        try:
            answer = self._post("broadcasthex", {"transaction": signed.transaction.hex()})
        except ChainReadError as error:
            unknown = str(error)
        if unknown is not None:
            raise NotConfirmed(f"{unknown}; the transaction may have been sent", signed.txid)
        if answer.get("result") is not True:
            refused = _tron_refusal(answer)
            raise SendRefused(refused)
        if answer.get("txid") != signed.txid:
            raise NotConfirmed("the node answered another transaction id", signed.txid)
        self._confirm(signed.txid, trigger)
        return signed.txid

    def _confirm(self, txid: str, trigger: bool) -> None:
        for attempt in range(_wait_attempts(self._wait, self._poll)):
            if attempt:
                self._sleep(self._poll)
            info: dict[str, Any] = {}
            try:
                info = self._post("gettransactioninfobyid", {"value": txid})
            except ChainReadError:
                continue
            if "blockNumber" not in info:
                continue
            receipt = info.get("receipt")
            result = receipt.get("result") if isinstance(receipt, dict) else None
            if info.get("result") == "FAILED":
                raise NotConfirmed("the transaction ended in FAILED", txid)
            if trigger:
                if result is None:
                    raise NotConfirmed("the transaction's receipt names no result", txid)
                if result != "SUCCESS":
                    raise NotConfirmed(f"the transaction ended in {result}", txid)
            elif result not in (None, "SUCCESS"):
                raise NotConfirmed(f"the transaction ended in {result}", txid)
            return
        raise NotConfirmed(
            f"the transaction was not confirmed within {int(self._wait)} seconds", txid
        )


def _bandwidth_bytes(raw: bytes) -> int:
    """The bandwidth a transaction takes: its serialized size once signed, and the room TRON
    keeps in it for its result."""
    return len(sign_tron(1, raw).transaction) + MAX_RESULT_BYTES


def _tron_refusal(answer: dict[str, Any]) -> str:
    """What TronGrid said when it refused a transaction: a code, and a message in hex."""
    code = str(answer.get("code", "UNKNOWN"))[:40]
    message = answer.get("message")
    text = ""
    if isinstance(message, str):
        try:
            text = bytes.fromhex(message).decode("utf-8", "replace")
        except ValueError:
            text = message
    return f"TronGrid refused the transaction: {code} {text[:_MESSAGE_LIMIT]}".rstrip()
