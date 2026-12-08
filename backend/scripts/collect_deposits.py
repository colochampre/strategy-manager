"""Collect what users paid into their deposit addresses, to the owner's wallet.

Run by the owner AT HOME, on a computer they trust, never on the server (paid-plans PP.5f,
D17, D26). This is the one place that signs a transaction: the server holds public keys only
and cannot move a coin. Money moves when ``--confirm`` is given, and real money cannot be
brought back.

First, on the server, ``scripts/print_deposit_addresses.py`` prints how many addresses are
assigned on each network. Then, here, once per run::

    cd backend
    uv run python scripts/collect_deposits.py \\
        --tron-count 12 --tron-destination T... --trx-price 0.25 \\
        --bsc-count 7 --bsc-destination 0x... --bnb-price 620               # preview
    uv run python scripts/collect_deposits.py <the same arguments> --confirm  # send

Either network may be left out (or given a count of 0). ``--max-cost-pct`` (10 by default) is
the largest share of an address's USDT that collecting it may cost. ``--trongrid-url`` and
``--bsc-rpc`` choose the endpoints (TronGrid and a public BNB Chain node by default), and the
environment variable ``TRONGRID_API_KEY``, when set, is sent to TronGrid as ``TRON-PRO-API-KEY``
and never printed.

What it asks: the BIP39 mnemonic and then its optional passphrase, WITHOUT echo, exactly as
``derive_deposit_keys.py`` does (and with the same refusal of the mnemonic given again as the
passphrase). The arguments are checked first, and the questions are asked only when they are
usable. The seed derives, on each network, the deposit addresses ``0/0`` ... ``0/count-1`` of
the deposit account (BIP44, ``m/44'/195'/0'`` on TRON and ``m/44'/60'/0'`` on BNB Chain) and the
GAS address, an address of the same seed outside it (``m/44'/195'/1'/0/0`` and
``m/44'/60'/1'/0/0``), which the owner funds with a little TRX and BNB. Common wallets restored
from the mnemonic do not show that account, which is why the script prints its address and
balance.

The destination is the owner's main wallet, per network, and is validated (TRON Base58Check;
BNB Chain ``0x`` and 40 hex digits, EIP-55 when mixed case). It is refused, before anything is
read, when it is one of the deposit addresses in the range or the gas address.

What it prints: per network, the gas address and its balance, the destination, and per address
that holds USDT its index, address, USDT, the estimated cost of collecting it (read from the
chain now: TRON's energy and bandwidth prices and activation fees, BNB Chain's gas price) and
whether it is worth it. An address is worth collecting when that cost, in USDT at the price
given with ``--trx-price`` or ``--bnb-price``, is at most ``--max-cost-pct`` of its USDT. Then
the total to collect, the total cost and the gas address's balance against what it must pay.
Without ``--confirm`` that is all: nothing is sent.

With ``--confirm``, per address worth it and in index order: the gas address sends the native
coin the transfer needs less what the address already holds (nothing when it holds enough),
the script waits for that to confirm, then the address sends its whole USDT balance to the
destination and the script waits for that receipt (a TRON transfer's must be ``SUCCESS``). A
network whose reads fail is skipped, and nothing is sent on it. A network whose gas address
cannot pay for the whole collection is refused, and nothing is sent on it. A failure while
sending stops THAT network: the script prints what was sent, with transaction ids, and what
was not, and retries nothing.

Every transaction is built and signed here, with the keys derived above (BNB Chain as a legacy
EIP-155 transaction on chain 56, TRON as a protobuf transaction whose id is the SHA-256 of its
raw data). Nothing a remote endpoint builds is signed, and no call carries the seed, a private
key or anything derived from them but signed transactions and public addresses.

It stores nothing, writes no file, and never prints the mnemonic, the passphrase, the seed, a
private key or a signature. The exit code is 0 when everything asked was done (or previewed),
1 when a network was skipped, refused or stopped, and 2 for arguments it will not act on.
"""

import argparse
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_UP, Decimal
from typing import NoReturn, Protocol

import collection_chains as chains
import collection_signing as signing
import derive_deposit_keys as derive
import httpx

from strategy_manager.billing.domain import secp256k1
from strategy_manager.billing.domain.deposit import (
    Network,
    bsc_address,
    keccak256,
    tron_address,
)
from strategy_manager.billing.domain.transfers import from_base_units, normalize_address

HARDENED = derive.HARDENED
DEFAULT_MAX_COST_PCT = Decimal(10)
DEFAULT_TRONGRID_URL = "https://api.trongrid.io"
DEFAULT_BSC_RPC = "https://bsc-dataseed.bnbchain.org"

#: The gas account: account 1 of the same coin type, outside the deposit account 0 (D26).
GAS_PATHS: dict[Network, tuple[str, tuple[int, ...]]] = {
    Network.TRON: ("m/44'/195'/1'/0/0", (HARDENED + 44, HARDENED + 195, HARDENED + 1, 0, 0)),
    Network.BSC: ("m/44'/60'/1'/0/0", (HARDENED + 44, HARDENED + 60, HARDENED + 1, 0, 0)),
}
_OPTIONS: dict[Network, tuple[str, str]] = {
    Network.TRON: ("tron", "trx"),
    Network.BSC: ("bsc", "bnb"),
}
_HEX_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
_PRICE_PLACES = Decimal("0.0001")


class UsageError(Exception):
    """The arguments cannot be acted on."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


class Chain(Protocol):
    native_symbol: str
    native_decimals: int
    usdt_decimals: int

    def prepare(self) -> None: ...
    def native_balance(self, address: str) -> int: ...
    def read(self, address: str) -> chains.Reading: ...
    def estimate(
        self, address: str, destination: str, reading: chains.Reading
    ) -> chains.Estimate: ...
    def top_up(self, key: int, gas_address: str, address: str, amount: int) -> str: ...
    def collect(
        self, key: int, address: str, destination: str, amount: int, limit: int
    ) -> str: ...


ChainFactory = Callable[[Network, argparse.Namespace, Mapping[str, str]], Chain]


# --- arguments ------------------------------------------------------------------------------


def is_valid_tron_address(address: str) -> bool:
    try:
        signing.tron_address_bytes(address)
    except signing.SigningError:
        return False
    return True


def is_valid_bsc_address(address: str) -> bool:
    """``0x`` and 40 hex digits; when the letters are in mixed case, they must be EIP-55's
    checksum (a letter is upper case when the matching nibble of the Keccak-256 of the lower
    case address is 8 or more). All lower or all upper case carries no checksum to check."""
    if not _HEX_ADDRESS.fullmatch(address):
        return False
    body = address[2:]
    letters = [c for c in body if c.isalpha()]
    if all(c.islower() for c in letters) or all(c.isupper() for c in letters):
        return True
    digest = keccak256(body.lower().encode("ascii")).hex()
    expected = "".join(
        c.upper() if c.isalpha() and int(digest[i], 16) >= 8 else c
        for i, c in enumerate(body.lower())
    )
    return body == expected


_VALID_ADDRESS: dict[Network, Callable[[str], bool]] = {
    Network.TRON: is_valid_tron_address,
    Network.BSC: is_valid_bsc_address,
}


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except ArithmeticError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"{text!r} is not a number")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description=(__doc__ or "").splitlines()[0])
    for network, (flag, coin) in _OPTIONS.items():
        parser.add_argument(
            f"--{flag}-count",
            type=int,
            help=f"{network.value} addresses assigned (the server's count)",
        )
        parser.add_argument(f"--{flag}-destination", help=f"the owner's {network.value} wallet")
        parser.add_argument(
            f"--{coin}-price", type=_decimal, help=f"USDT per {coin.upper()}, to weigh the cost"
        )
    parser.add_argument(
        "--max-cost-pct",
        type=_decimal,
        default=DEFAULT_MAX_COST_PCT,
        help="the largest share of an address's USDT that collecting it may cost (default 10)",
    )
    parser.add_argument("--confirm", action="store_true", help="send; without it, preview only")
    parser.add_argument("--trongrid-url", default=DEFAULT_TRONGRID_URL)
    parser.add_argument("--bsc-rpc", default=DEFAULT_BSC_RPC)
    return parser


@dataclass(frozen=True, slots=True)
class Job:
    network: Network
    count: int
    destination: str
    price: Decimal


def jobs_of(args: argparse.Namespace) -> list[Job]:
    """The networks to collect, in the order TRON then BNB Chain."""
    jobs: list[Job] = []
    for network, (flag, coin) in _OPTIONS.items():
        count = getattr(args, f"{flag}_count")
        destination = getattr(args, f"{flag}_destination")
        price = getattr(args, f"{coin}_price")
        if not count:
            continue
        jobs.append(Job(network, count, destination, price))
    return jobs


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    args = _parser().parse_args(argv)
    if not Decimal(0) < args.max_cost_pct <= Decimal(100):
        raise UsageError("--max-cost-pct must be above 0 and at most 100")
    for network, (flag, coin) in _OPTIONS.items():
        count = getattr(args, f"{flag}_count")
        destination = getattr(args, f"{flag}_destination")
        price = getattr(args, f"{coin}_price")
        if count is None and destination is not None:
            raise UsageError(f"--{flag}-destination needs --{flag}-count")
        if count is not None and count < 0:
            raise UsageError(f"--{flag}-count cannot be negative")
        if not count:
            continue
        if destination is None:
            raise UsageError(f"--{flag}-count needs --{flag}-destination")
        if not _VALID_ADDRESS[network](destination):
            raise UsageError(
                f"the {network.value} destination is not a valid {network.value} address"
            )
        if price is None or price <= 0:
            raise UsageError(f"--{flag}-count needs --{coin}-price above 0")
    if not jobs_of(args):
        raise UsageError("name a network to collect: --tron-count and/or --bsc-count")
    return args


def make_chain(
    network: Network,
    args: argparse.Namespace,
    environ: Mapping[str, str],
    transport: httpx.BaseTransport | None = None,
) -> Chain:
    if network is Network.TRON:
        return chains.TronChain(
            args.trongrid_url, api_key=environ.get("TRONGRID_API_KEY") or None, transport=transport
        )
    return chains.BscChain(args.bsc_rpc, transport=transport)


# --- derivation -----------------------------------------------------------------------------


def _address_of(key: int, network: Network) -> str:
    point = secp256k1.multiply(secp256k1.G, key)
    assert point is not None
    compressed = secp256k1.compress(point)
    return tron_address(compressed) if network is Network.TRON else bsc_address(compressed)


@dataclass(frozen=True, slots=True)
class Slot:
    index: int
    address: str
    key: int = field(repr=False)


@dataclass(frozen=True, slots=True)
class Keys:
    gas_address: str
    gas_key: int = field(repr=False)
    slots: tuple[Slot, ...]


def derive_keys(seed: bytes, network: Network, count: int) -> Keys:
    gas_key = derive.private_key_at(seed, GAS_PATHS[network][1])
    external = derive.node_at(seed, (*derive.ACCOUNTS[network][1], 0))
    slots = []
    for index in range(count):
        key = derive.child_key(external, index)
        slots.append(Slot(index, _address_of(key, network), key))
    return Keys(_address_of(gas_key, network), gas_key, tuple(slots))


def refusal(job: Job, keys: Keys) -> str | None:
    """Why the destination cannot be used, or ``None``."""
    wanted = normalize_address(job.network, job.destination)
    if wanted == normalize_address(job.network, keys.gas_address):
        return f"The {job.network.value} destination {job.destination} is the gas address."
    for slot in keys.slots:
        if wanted == normalize_address(job.network, slot.address):
            return (
                f"The {job.network.value} destination {job.destination} is a deposit address "
                f"(0/{slot.index}) in the range being collected: it belongs to a user."
            )
    return None


# --- plan -----------------------------------------------------------------------------------


def _fmt(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _cost_usdt(value: Decimal) -> Decimal:
    return value.quantize(_PRICE_PLACES, rounding=ROUND_UP)


@dataclass(frozen=True, slots=True)
class Row:
    slot: Slot
    reading: chains.Reading
    estimate: chains.Estimate
    usdt: Decimal
    cost: Decimal  #: in the native coin
    cost_usdt: Decimal
    worth: bool


@dataclass(frozen=True, slots=True)
class Plan:
    job: Job
    chain: Chain
    keys: Keys
    gas_balance: int
    holding: int  #: how many addresses of the range hold USDT
    rows: tuple[Row, ...]  #: the ones holding USDT, in index order

    @property
    def worthwhile(self) -> list[Row]:
        return [row for row in self.rows if row.worth]

    @property
    def needed(self) -> int:
        return sum(row.estimate.spend for row in self.worthwhile)

    @property
    def funded(self) -> bool:
        return self.gas_balance >= self.needed


def plan_network(job: Job, chain: Chain, keys: Keys, max_cost_pct: Decimal) -> Plan:
    """Every read a collection needs. Raises ``ChainReadError`` when one fails, and nothing
    has been sent by then."""
    chain.prepare()
    gas_balance = chain.native_balance(keys.gas_address)
    rows: list[Row] = []
    holding = 0
    for slot in keys.slots:
        reading = chain.read(slot.address)
        if reading.usdt <= 0:
            continue
        holding += 1
        estimate = chain.estimate(slot.address, job.destination, reading)
        usdt = from_base_units(reading.usdt, chain.usdt_decimals)
        cost = from_base_units(estimate.cost, chain.native_decimals)
        cost_usdt = _cost_usdt(cost * job.price)
        rows.append(
            Row(
                slot,
                reading,
                estimate,
                usdt,
                cost,
                cost_usdt,
                worth=cost_usdt <= usdt * max_cost_pct / 100,
            )
        )
    return Plan(job, chain, keys, gas_balance, holding, tuple(rows))


def render_plan(plan: Plan, max_cost_pct: Decimal) -> list[str]:
    chain, job = plan.chain, plan.job
    symbol = chain.native_symbol

    def native(raw: int) -> str:
        return f"{_fmt(from_base_units(raw, chain.native_decimals))} {symbol}"

    last = job.count - 1
    lines = [
        f"== {job.network.value} ==",
        f"  Gas address: {plan.keys.gas_address}  ({GAS_PATHS[job.network][0]}), "
        f"balance {native(plan.gas_balance)}",
        f"  Destination: {job.destination}",
        f"  Read {job.count} deposit addresses (0/0 .. 0/{last}); {plan.holding} hold USDT.",
    ]
    for row in plan.rows:
        decision = (
            "COLLECT"
            if row.worth
            else f"SKIP: its cost is above {_fmt(max_cost_pct)}% of its USDT"
        )
        lines.append(
            f"  [{row.slot.index}] {row.slot.address}  {_fmt(row.usdt)} USDT  "
            f"cost {_fmt(row.cost)} {symbol} (~{_fmt(row.cost_usdt)} USDT)  {decision}"
        )
    worth = plan.worthwhile
    total = sum((row.usdt for row in worth), Decimal(0))
    cost = sum((row.cost for row in worth), Decimal(0))
    cost_usdt = sum((row.cost_usdt for row in worth), Decimal(0))
    lines.append(
        f"  To collect: {_fmt(total)} USDT from {len(worth)} of {plan.holding} addresses "
        f"holding USDT; cost {_fmt(cost)} {symbol} (~{_fmt(cost_usdt)} USDT)"
    )
    verdict = (
        "enough"
        if plan.funded
        else f"NOT enough, short by {native(plan.needed - plan.gas_balance)}"
    )
    lines.append(
        f"  Funding: the gas address needs {native(plan.needed)} and holds "
        f"{native(plan.gas_balance)}: {verdict}"
    )
    return lines


# --- sending --------------------------------------------------------------------------------


def _indexes(rows: Sequence[Row]) -> str:
    return ", ".join(f"[{row.slot.index}]" for row in rows) or "none"


def send_plan(plan: Plan) -> tuple[list[str], bool]:
    """Send, per address worth it and in index order, the top-up and then the USDT, each
    confirmed before the next. A failure stops the network."""
    chain, job, keys = plan.chain, plan.job, plan.keys
    symbol = chain.native_symbol
    lines: list[str] = []
    done: list[Row] = []
    topped_up_only: list[Row] = []
    worth = plan.worthwhile
    for position, row in enumerate(worth):
        index = row.slot.index
        step = "top-up"
        try:
            if row.estimate.topup > 0:
                txid = chain.top_up(
                    keys.gas_key, keys.gas_address, row.slot.address, row.estimate.topup
                )
                amount = _fmt(from_base_units(row.estimate.topup, chain.native_decimals))
                lines.append(f"  [{index}] top-up {amount} {symbol} sent and confirmed: {txid}")
                topped_up_only.append(row)
            step = "USDT transfer"
            txid = chain.collect(
                row.slot.key,
                row.slot.address,
                job.destination,
                row.reading.usdt,
                row.estimate.limit,
            )
            lines.append(
                f"  [{index}] collected {_fmt(row.usdt)} USDT, sent and confirmed: {txid}"
            )
            if row in topped_up_only:
                topped_up_only.remove(row)
            done.append(row)
        except chains.SendRefused as error:
            lines.append(f"  STOPPED at [{index}] ({step}): {error}")
            lines.append("  The node refused it: the transaction is not on the chain.")
            return _stopped(lines, done, topped_up_only, worth[position + 1 :]), False
        except chains.NotConfirmed as error:
            lines.append(f"  STOPPED at [{index}] ({step}): {error}")
            lines.append(
                f"  Transaction {error.txid} may be on the chain: check it before running again."
            )
            return _stopped(lines, done, topped_up_only, worth[position + 1 :]), False
        except chains.ChainReadError as error:
            lines.append(f"  STOPPED at [{index}] ({step}): {error}")
            lines.append("  It was a read that failed, before anything of this step was sent.")
            return _stopped(lines, done, topped_up_only, worth[position + 1 :]), False
    lines.append(f"  Sent: {_indexes(done)}")
    lines.append("  Not sent: none")
    return lines, True


def _stopped(
    lines: list[str], done: list[Row], topped_up_only: list[Row], untouched: Sequence[Row]
) -> list[str]:
    lines.append(f"  Sent: {_indexes(done)}")
    if topped_up_only:
        lines.append(
            f"  Topped up but not collected: {_indexes(topped_up_only)} "
            "(the native coin sent stays in the address)"
        )
    lines.append(f"  Not sent: {_indexes(untouched)}")
    return lines


# --- main -----------------------------------------------------------------------------------


def main(
    argv: Sequence[str] | None = None,
    *,
    make_chain: ChainFactory = make_chain,
    environ: Mapping[str, str] = os.environ,
) -> int:
    try:
        args = parse_args(argv)
    except UsageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except SystemExit as error:  # --help
        return error.code if isinstance(error.code, int) else 0
    jobs = jobs_of(args)

    seed = derive.read_seed()
    if seed is None:
        return 1
    keys = {job.network: derive_keys(seed, job.network, job.count) for job in jobs}
    del seed
    for job in jobs:
        reason = refusal(job, keys[job.network])
        if reason is not None:
            print(f"error: {reason} Nothing was read or sent.", file=sys.stderr)
            return 2

    code = 0
    mode = "SENDING (--confirm)" if args.confirm else "PREVIEW"
    print(f"Collection of deposit addresses: {mode}")
    for job in jobs:
        print()
        chain = make_chain(job.network, args, environ)
        try:
            plan = plan_network(job, chain, keys[job.network], args.max_cost_pct)
        except chains.ChainReadError as error:
            print(f"{job.network.value}: skipped, {error}; nothing was sent on it.")
            code = 1
            continue
        print("\n".join(render_plan(plan, args.max_cost_pct)))
        if not args.confirm:
            continue
        if not plan.funded:
            print(
                f"  {job.network.value}: nothing was sent, the gas address cannot pay for "
                "the whole collection."
            )
            code = 1
            continue
        if not plan.worthwhile:
            print("  Nothing worth collecting.")
            continue
        sent, ok = send_plan(plan)
        print("\n".join(sent))
        if not ok:
            code = 1
    if not args.confirm:
        print()
        print("Preview only: nothing was sent. Run again with --confirm to send.")
    return code


if __name__ == "__main__":
    sys.exit(main())
