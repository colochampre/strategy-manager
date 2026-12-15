"""Moves USDT from the BingX funding or spot account into the perpetual wallet.

This is NOT a test. It needs a real API key and it MOVES REAL MONEY between the
user's own BingX accounts (CLAUDE.md rule 1: no test may require a real API
credential).

Nothing leaves the exchange: it is a transfer between the user's own accounts,
and a key with the withdraw permission is never accepted into the vault.

**It previews by default and only moves with ``--confirm``**, as
``transfer_bybit_funds.py`` does, for the same reason: an unintended preview
costs nothing, an unintended transfer is a number to move back.

**Why it exists.** A deposit lands outside the perpetual wallet, and the pool
reads only that wallet, so money nobody moves is capital the allocation engine
cannot see (bingx BX.1).

**No retry, ever.** BingX's transfer takes no client-supplied id, so unlike
Bybit's it cannot be made idempotent: a repeated request is a second transfer.
The script sends one request. When its outcome is unknown (a timeout, a body
that is not BingX's answer, a "system busy" or internal-error code, balances
that cannot be read afterwards) it says so and asks for the balances to be
read before anyone runs it again. Only an authentication refusal is reported
as "nothing was moved".

**The account answers, not the acknowledgement.** BingX can answer ``code`` 0
with a non-empty ``transferErrorMsg``, which is a failed transfer. And after an
acknowledged one, the balances are read again: the transfer is reported as done
only when the perpetual wallet shows it.

Nothing printed carries a key, an IP, an account id or the transfer's id.

Usage, run by the owner on the VPS:
    cd backend
    uv run python scripts/transfer_bingx_funds.py --user-email <e-mail>            # preview
    uv run python scripts/transfer_bingx_funds.py --user-email <e-mail> --confirm  # moves 5 USDT
    uv run python scripts/transfer_bingx_funds.py --user-email <e-mail> --amount 50 --confirm
    (add --from spot to move from the spot account instead of the funding account)
"""

import argparse
import asyncio
import sys
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final, Protocol

from probe_credentials import add_user_email_argument, announce, vault_credentials

from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.bingx import EXCHANGE
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.factory import (
    read_only_client,
    signed_transport,
)
from strategy_manager.shared.infrastructure.bingx.read_client import (
    BingxAssetBalance,
    BingxCurrencyBalance,
    BingxReadOnlyClient,
)
from strategy_manager.shared.infrastructure.bingx.redaction import redact
from strategy_manager.shared.infrastructure.bingx.signer import BingxCredentials
from strategy_manager.shared.infrastructure.bingx.transport import BingxTransport

TRANSFER_PATH: Final = "/openApi/api/asset/v1/transfer"
SOURCES: Final = ("fund", "spot")
DESTINATION: Final = "USDTMPerp"
COIN: Final = "USDT"

DEFAULT_AMOUNT: Final = Decimal("5")

# A ceiling this script will not cross whatever the arguments say. Not a business
# rule: a guard against a typo in a number typed at a terminal that moves money.
MAX_AMOUNT: Final = Decimal("1000")

# The codes that refuse a request before anything runs: a bad signature, a missing permission,
# an unknown key, an IP off the key's list. Any other code (BingX's own reference lists
# "system busy" and internal errors such as 100500 and 109500) may come after the work was
# done, so it is an unknown outcome, never "nothing was moved".
REFUSED_BEFORE_EXECUTION: Final = frozenset({"100001", "100004", "100413", "100419"})


class TransferVenue(Protocol):
    async def fund_balances(self) -> list[BingxAssetBalance]: ...

    async def spot_balances(self) -> list[BingxAssetBalance]: ...

    async def perpetual_balances(self) -> list[BingxCurrencyBalance]: ...

    async def transfer(self, params: Mapping[str, str]) -> Any: ...


class LiveBingx:
    """The real venue: the read-only client for balances, the signed transport for the one
    write."""

    def __init__(self, client: BingxReadOnlyClient, transport: BingxTransport) -> None:
        self._client = client
        self._transport = transport

    async def fund_balances(self) -> list[BingxAssetBalance]:
        return await self._client.fund_balances()

    async def spot_balances(self) -> list[BingxAssetBalance]:
        return await self._client.spot_balances()

    async def perpetual_balances(self) -> list[BingxCurrencyBalance]:
        return await self._client.balances()

    async def transfer(self, params: Mapping[str, str]) -> Any:
        return await self._transport.post(TRANSFER_PATH, params)


def amount_refusal(amount: Decimal) -> str | None:
    """Why an amount typed at the terminal is refused before anything is read, or None."""
    if not amount.is_finite() or amount <= 0:
        return "the amount must be positive"
    if amount > MAX_AMOUNT:
        return (
            f"{amount} exceeds this script's ceiling of {MAX_AMOUNT} {COIN}; raise MAX_AMOUNT "
            "deliberately if that is really intended"
        )
    return None


def _free(balances: list[BingxAssetBalance]) -> Decimal:
    return sum((row.free for row in balances if row.asset.upper() == COIN), Decimal(0))


def _perpetual(balances: list[BingxCurrencyBalance]) -> Decimal:
    return sum((row.balance for row in balances if row.asset.upper() == COIN), Decimal(0))


async def _show(venue: TransferVenue, label: str) -> dict[str, Decimal]:
    held = {
        "fund": _free(await venue.fund_balances()),
        "spot": _free(await venue.spot_balances()),
        "perpetual": _perpetual(await venue.perpetual_balances()),
    }
    print(
        f"  {label:<7} fund={held['fund']} {COIN} free   spot={held['spot']} {COIN} free   "
        f"perpetual={held['perpetual']} {COIN}"
    )
    return held


def _unknown(reason: str) -> None:
    print(
        f"\nOUTCOME UNKNOWN: {reason}.\n"
        "  The money may or may not have moved. Read the balances (run this without --confirm)\n"
        "  before running it again. BingX takes no client id for a transfer:\n"
        "  a second run is a second transfer.",
        file=sys.stderr,
    )


async def _show_after(venue: TransferVenue) -> dict[str, Decimal] | None:
    """The balances once the request is sent, or None when they cannot be read. A transfer
    may have happened by then, so a failed read is never left as a bare traceback."""
    print()
    try:
        return await _show(venue, "after")
    except BingxApiError as exc:
        _unknown(f"the balances could not be read after the request ({exc})")
        return None


async def run_transfer(venue: TransferVenue, *, source: str, amount: Decimal, confirm: bool) -> int:
    """Previews, or with ``confirm`` moves ``amount`` USDT from ``source`` into the perpetual
    wallet. Returns the exit code."""
    before = await _show(venue, "before")
    if before[source] < amount:
        print(
            f"\nREFUSING: {source} holds {before[source]} {COIN} free, which is less than the "
            f"{amount} requested. Nothing was sent.",
            file=sys.stderr,
        )
        return 1
    if not confirm:
        print(
            f"\nPREVIEW ONLY. Nothing was moved.\n"
            f"  Re-run with --confirm to move {amount} {COIN} from {source} into the perpetual "
            "wallet."
        )
        return 0

    params = {
        "fromAccount": source,
        "toAccount": DESTINATION,
        "asset": COIN,
        "amount": format(amount.normalize(), "f"),
    }
    print(f"\n  POST {TRANSFER_PATH}  {source} -> {DESTINATION}  {params['amount']} {COIN}")
    try:
        data = await venue.transfer(params)
    except BingxApiError as exc:
        if exc.code in REFUSED_BEFORE_EXECUTION:
            print(f"\nREFUSED code={exc.code}: {exc}. Nothing was moved.", file=sys.stderr)
            return 1
        _unknown(str(exc))
        await _show_after(venue)
        return 1

    if not isinstance(data, dict):
        _unknown("BingX acknowledged with something that is not an object")
        await _show_after(venue)
        return 1
    error = str(data.get("transferErrorMsg") or "").strip()
    if error:
        print(f"\nFAILED: BingX answered {redact(error)!r}.", file=sys.stderr)
        await _show_after(venue)
        return 1
    tran_id = str(data.get("tranId") or data.get("transferId") or "")
    print(f"  acknowledged, transfer id <{len(tran_id)} chars>")

    # The acknowledgement is not the outcome. Ask the account.
    after = await _show_after(venue)
    if after is None:
        return 1
    if after["perpetual"] < before["perpetual"] + amount:
        print(
            f"\nThe perpetual wallet does not show it yet: {before['perpetual']} -> "
            f"{after['perpetual']} {COIN}. Read the balances again before concluding anything, "
            "and do not run the transfer again until they settle.",
            file=sys.stderr,
        )
        return 1
    print(f"\nmoved {amount} {COIN} from {source} into the perpetual wallet")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--amount", type=Decimal, default=DEFAULT_AMOUNT)
    parser.add_argument(
        "--from",
        dest="source",
        choices=SOURCES,
        default="fund",
        help="the account the USDT leaves: the funding account (default) or the spot account",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="actually move the money. Without it this only previews.",
    )
    add_user_email_argument(parser)
    args = parser.parse_args()
    amount: Decimal = args.amount

    refusal = amount_refusal(amount)
    if refusal is not None:
        print(f"REFUSING: {refusal}. Nothing was read or sent.", file=sys.stderr)
        return 1

    settings = get_settings()
    print(f"BingX base URL: {settings.bingx_base_url}")
    print(f"Moving {amount} {COIN}: {args.source} -> {DESTINATION} (the perpetual wallet)")
    print("Nothing leaves the exchange. A key that can withdraw is never in the vault.\n")

    async with vault_credentials(settings, EXCHANGE, user_email=args.user_email) as vaulted:
        credentials = BingxCredentials(api_key=vaulted.api_key, api_secret=vaulted.api_secret)
        announce(vaulted, f"vault ({EXCHANGE})")
        async with (
            read_only_client(settings, credentials) as client,
            signed_transport(settings, credentials) as transport,
        ):
            return await run_transfer(
                LiveBingx(client, transport),
                source=args.source,
                amount=amount,
                confirm=args.confirm,
            )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
