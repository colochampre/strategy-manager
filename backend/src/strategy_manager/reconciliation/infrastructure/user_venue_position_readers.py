"""Which position readers read ONE user's account (multi-user design AD10).

Implements ``UserVenuePositionReadersPort`` over a fixed set of per-user registries, signed
with each user's own vault key. A user absent from the set (no active key this cycle, or no
enabled pool) resolves to ``None``: the reconciled close (manual-trading MT.5a) then cannot show
the venue flat and books nothing, and says so. There is deliberately no fallback to ANOTHER
user's registry: that would read someone else's account and close this user's ledger by it.
"""

from collections.abc import Mapping
from uuid import UUID

from strategy_manager.reconciliation.application.ports import VenuePositionReaderRegistryPort


class UserVenuePositionReaders:
    def __init__(self, by_user: Mapping[UUID, VenuePositionReaderRegistryPort]) -> None:
        self._by_user = dict(by_user)

    def for_user(self, user_id: UUID) -> VenuePositionReaderRegistryPort | None:
        return self._by_user.get(user_id)
