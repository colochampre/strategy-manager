"""Print the first deposit addresses of each configured extended key.

Run by the owner ON THE SERVER, before any user sees an address (paid-plans PP.5b, D16,
D21)::

    cd backend && uv run python scripts/print_deposit_addresses.py [--count N]

For each network it prints the addresses at ``0/0`` ... ``0/N-1`` below the extended public
key in ``DEPOSIT_XPUB_TRON`` and ``DEPOSIT_XPUB_BSC`` (5 by default). The owner compares
them with the ones their own wallet shows for the same accounts: a wrong address loses what
is sent to it, for good. A network with no key is reported as not configured. The keys
themselves are never printed, and nothing is stored.
"""

import argparse
import sys
from collections.abc import Mapping, Sequence

from strategy_manager.billing.domain.deposit import (
    InvalidExtendedKeyError,
    Network,
    deposit_address,
    parse_xpub,
)
from strategy_manager.shared.config import get_settings

DEFAULT_COUNT = 5


def render(xpubs: Mapping[Network, str | None], count: int) -> tuple[list[str], bool]:
    """The report, and whether every configured key parsed."""
    lines: list[str] = []
    ok = True
    for network in Network:
        xpub = xpubs.get(network)
        if not xpub:
            lines.append(f"{network.value}: not configured")
            continue
        try:
            parse_xpub(xpub)
        except InvalidExtendedKeyError:
            lines.append(f"{network.value}: the configured key does not parse")
            ok = False
            continue
        lines.append(f"{network.value}:")
        for index in range(count):
            lines.append(f"  0/{index}: {deposit_address(xpub, network, index)}")
    return lines, ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="addresses per network")
    args = parser.parse_args(argv)
    settings = get_settings()
    lines, ok = render(
        {Network.TRON: settings.deposit_xpub_tron, Network.BSC: settings.deposit_xpub_bsc},
        max(args.count, 0),
    )
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
