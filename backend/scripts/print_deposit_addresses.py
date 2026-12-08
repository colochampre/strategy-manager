"""Print the first deposit addresses of each configured extended key.

Run by the owner ON THE SERVER, before any user sees an address (paid-plans PP.5b, D16,
D21)::

    cd backend && uv run python scripts/print_deposit_addresses.py [--count N]

For each network it prints the addresses at ``0/0`` ... ``0/N-1`` below the extended public
key in ``DEPOSIT_XPUB_TRON`` and ``DEPOSIT_XPUB_BSC`` (5 by default). The owner compares
them with the ones their own wallet shows for the same accounts: a wrong address loses what
is sent to it, for good. A network with no key is reported as not configured. The keys
themselves are never printed, and nothing is stored.

It also prints, per network, how many addresses are assigned (read from the database's
``deposit_addresses``: a count of N means ``0/0`` ... ``0/N-1``, since indexes start at 0 and
are never reused) and the two numbers the home collection script takes, ``--tron-count`` and
``--bsc-count`` (``scripts/collect_deposits.py``). Counts only: no address of a user is read.
When the database cannot be read it says so, without saying why, and fails.
"""

import argparse
import asyncio
import sys
from collections.abc import Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.billing.domain.deposit import (
    InvalidExtendedKeyError,
    Network,
    deposit_address,
    parse_xpub,
)
from strategy_manager.billing.infrastructure.models import DepositAddressRow
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.db import engine, session_factory

DEFAULT_COUNT = 5


def render(
    xpubs: Mapping[Network, str | None],
    count: int,
    assigned: Mapping[Network, int] | None = None,
) -> tuple[list[str], bool]:
    """The report, and whether every configured key parsed. With ``assigned``, each network
    also says how many of its addresses are assigned."""
    lines: list[str] = []
    ok = True
    for network in Network:
        xpub = xpubs.get(network)
        if not xpub:
            lines.append(f"{network.value}: not configured")
        else:
            try:
                parse_xpub(xpub)
            except InvalidExtendedKeyError:
                lines.append(f"{network.value}: the configured key does not parse")
                ok = False
            else:
                lines.append(f"{network.value}:")
                for index in range(count):
                    lines.append(f"  0/{index}: {deposit_address(xpub, network, index)}")
        if assigned is not None:
            lines.append(f"  assigned: {assigned.get(network, 0)}")
    return lines, ok


async def assigned_counts(session: AsyncSession) -> dict[Network, int]:
    """How many addresses are assigned on each network, read from ``deposit_addresses``. The
    indexes start at 0 and are never reused, so a count of N means ``0/0`` ... ``0/N-1``."""
    rows = await session.execute(
        select(DepositAddressRow.network, func.count()).group_by(DepositAddressRow.network)
    )
    found = {row[0]: int(row[1]) for row in rows}
    return {network: found.get(network.value, 0) for network in Network}


async def _read_assigned_counts() -> dict[Network, int]:
    try:
        async with session_factory() as session:
            return await assigned_counts(session)
    finally:
        await engine.dispose()


def read_assigned_counts() -> dict[Network, int]:
    return asyncio.run(_read_assigned_counts())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="addresses per network")
    args = parser.parse_args(argv)
    settings = get_settings()
    counts: dict[Network, int] | None = None
    unreadable = False
    try:
        counts = read_assigned_counts()
    except Exception:  # noqa: BLE001 - whatever it was, it names a DSN: say nothing of it
        unreadable = True
    lines, ok = render(
        {Network.TRON: settings.deposit_xpub_tron, Network.BSC: settings.deposit_xpub_bsc},
        max(args.count, 0),
        counts,
    )
    if counts is not None:
        lines.append(
            "collect_deposits.py takes: "
            f"--tron-count {counts.get(Network.TRON, 0)} --bsc-count {counts.get(Network.BSC, 0)}"
        )
    if unreadable:
        lines.append("assigned: unavailable (the database could not be read)")
    print("\n".join(lines))
    return 0 if ok and not unreadable else 1


if __name__ == "__main__":
    sys.exit(main())
