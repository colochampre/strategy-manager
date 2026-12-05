"""Giving a user their deposit address on a network (paid-plans PP.5b, S7, D16, D21).

The first request on a network assigns the next index, under that network's advisory lock;
every later one answers the address already given. The address is stored with its index and
never derived again, so replacing an extended key later changes nothing already given.

This path takes no ``billing_accounts`` lock: an address is not a balance, and a user
choosing an address never waits on a purchase.
"""

import logging
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from strategy_manager.billing.application.ports import CommitPort, DepositAddressStore
from strategy_manager.billing.domain.deposit import (
    AssignedAddress,
    InvalidExtendedKeyError,
    Network,
    deposit_address,
    parse_xpub,
)
from strategy_manager.billing.domain.purchase import BillingRefusal, BillingRefusedError

logger = logging.getLogger(__name__)


class AssignDepositAddress:
    def __init__(
        self,
        store: DepositAddressStore,
        xpubs: Mapping[Network, str | None],
        commit: CommitPort,
    ) -> None:
        self._store = store
        self._xpubs = xpubs
        self._commit = commit

    async def execute(self, user_id: UUID, network: Network, now: datetime) -> AssignedAddress:
        if not await self._store.user_exists(user_id):
            raise BillingRefusedError(BillingRefusal.USER_NOT_FOUND)
        existing = await self._store.address_of(user_id, network)
        if existing is not None:
            return existing
        xpub = self._xpubs.get(network)
        if not xpub:
            raise BillingRefusedError(BillingRefusal.NETWORK_NOT_CONFIGURED)
        try:
            parse_xpub(xpub)
        except InvalidExtendedKeyError:
            # Never the key itself: it is configuration, and the log is not the place for it.
            logger.error("The extended key configured for %s does not parse", network.value)
            raise BillingRefusedError(BillingRefusal.NETWORK_NOT_CONFIGURED) from None
        await self._store.lock_network(network)
        # The same user may have asked twice at once: the first one's row is visible now.
        existing = await self._store.address_of(user_id, network)
        if existing is not None:
            await self._commit.commit()  # nothing to write: let go of the lock
            return existing
        index = await self._store.next_index(network)
        try:
            address = deposit_address(xpub, network, index)
        except InvalidExtendedKeyError:
            logger.error("No address can be derived for %s at its next index", network.value)
            raise BillingRefusedError(BillingRefusal.NETWORK_NOT_CONFIGURED) from None
        given = AssignedAddress(network, address, index)
        await self._store.add(user_id, given, now)
        await self._commit.commit()
        return given
