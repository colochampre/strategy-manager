"""Reading the payments into the balance (paid-plans PP.5c, S7, S8, D22).

``ScanDeposits`` reads each network on its own through its reader, matches every transfer's
recipient to an address given to a user, and credits it through ``CreditPayment``: the one
place that knows a payment is credited once, by its network and transaction, whatever its
amount. This module decides nothing about money.

What it keeps:

* **One network failing does not stop the other.** A reader that fails, and anything else that
  goes wrong on that network, is logged with the network's name and left for the next run,
  which reads the same ground again: crediting is idempotent, so a repeated read costs nothing.
* **A cursor moves only forward, and only after the credits it covers were committed.** A
  network read by block range hands over one batch per range; the range's credits are
  committed one by one, then the cursor, in that order. A credit that fails stops the network
  there, with the cursor where the last good range left it.
* **Unknown recipients and amounts of zero are ignored**, not credited and not errors: a
  transfer to an address nobody was given is none of ours, and zero adds nothing to a balance.
* **A transfer from before its address was given is not credited**, and is logged as a
  WARNING. Every address is the owner's wallet's own, and its first one is the address the
  wallet shows, so whatever reached it earlier is not the user's money: it stays in the
  wallet. TRON is read with each address's whole history, and BNB Chain's first read looks
  back a day or more, so both would otherwise credit it. ``CLOCK_GRACE`` absorbs the
  difference between the server's clock and a block's.
"""

import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from strategy_manager.billing.application.use_cases import CreditOutcome
from strategy_manager.billing.domain.deposit import Network
from strategy_manager.billing.domain.transfers import IncomingTransfer, normalize_address
from strategy_manager.shared.application.ports import ClockPort

logger = logging.getLogger(__name__)

#: How far a transfer's block may be dated before its address was stored and still be
#: credited. A payment cannot come before its address was shown, but the server's clock and a
#: block's are different clocks, and a few minutes between them must never cost a payment.
CLOCK_GRACE = timedelta(minutes=10)


class DepositReadError(RuntimeError):
    """A reader could not read its network: the service refused, or answered something it
    cannot read. The message names no URL and no key: it is logged as it is."""


@dataclass(frozen=True, slots=True)
class TransferBatch:
    """What one read gave. ``through_block`` is the last block the batch covers, ``None`` for
    a network read with no cursor: once the batch's credits are committed, the next run may
    start after it."""

    transfers: tuple[IncomingTransfer, ...]
    through_block: int | None = None


class DepositReader(Protocol):
    """One network's confirmed incoming USDT transfers to the given addresses, as stored."""

    network: Network

    def read(
        self, addresses: Sequence[str], after_block: int | None
    ) -> AsyncIterator[TransferBatch]:
        """Batches in order. ``after_block`` is the cursor, ``None`` before the first run."""
        ...


@dataclass(frozen=True, slots=True)
class GivenAddress:
    """Who an address was given to, and when."""

    user_id: UUID
    given_at: datetime


class DepositScanStore(Protocol):
    async def addresses(self, network: Network) -> Mapping[str, GivenAddress]:
        """Every address given on the network, as stored, with its user and when it was given."""
        ...

    async def cursor(self, network: Network) -> int | None: ...

    async def save_cursor(self, network: Network, block: int, now: datetime) -> None:
        """Moves the cursor to ``block`` when that is forward of where it is, and only then."""
        ...


class Crediting(Protocol):
    async def execute(
        self, user_id: UUID, *, amount: Decimal, network: str, tx_id: str, now: datetime
    ) -> CreditOutcome: ...


class TransactionPort(Protocol):
    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


@dataclass(slots=True)
class NetworkScan:
    network: Network
    #: Transfers credited by this run, and transfers read that were already credited.
    credited: int = 0
    already_credited: int = 0
    #: Transfers ignored: to an address nobody was given, or of zero.
    ignored: int = 0
    failed: bool = False


@dataclass(slots=True)
class ScanReport:
    networks: list[NetworkScan] = field(default_factory=list)


class ScanDeposits:
    def __init__(
        self,
        readers: Sequence[DepositReader],
        store: DepositScanStore,
        credit: Crediting,
        transaction: TransactionPort,
        clock: ClockPort,
    ) -> None:
        self._readers = readers
        self._store = store
        self._credit = credit
        self._transaction = transaction
        self._clock = clock

    async def execute(self) -> ScanReport:
        report = ScanReport()
        for reader in self._readers:
            scan = NetworkScan(reader.network)
            report.networks.append(scan)
            try:
                await self._read(reader, scan)
            except Exception as error:
                # Whatever it was, this network is left for the next run and the others go on.
                # The reader's own errors name no URL and no key; the rest cannot carry one.
                await self._transaction.rollback()
                scan.failed = True
                logger.error(
                    "deposit scan: reading %s failed, and is left for the next run: %s: %s",
                    reader.network.value,
                    type(error).__name__,
                    error,
                )
        return report

    async def _read(self, reader: DepositReader, scan: NetworkScan) -> None:
        network = reader.network
        given = await self._store.addresses(network)
        if not given:
            # Nobody was given an address here, so there is nothing to read, and a cursor
            # moved past blocks nobody looked at would hide a payment to the first address.
            return
        owners = {normalize_address(network, address): owner for address, owner in given.items()}
        after = await self._store.cursor(network)
        async for batch in reader.read(list(given), after):
            for transfer in batch.transfers:
                owner = owners.get(normalize_address(network, transfer.recipient))
                if owner is None or transfer.amount <= 0:
                    scan.ignored += 1
                    continue
                if transfer.at < owner.given_at - CLOCK_GRACE:
                    scan.ignored += 1
                    logger.warning(
                        "deposit scan: a %s transfer of %s USDT arrived before its address was "
                        "given, so it is not credited; it stays in the wallet",
                        network.value,
                        transfer.amount,
                    )
                    continue
                outcome = await self._credit.execute(
                    owner.user_id,
                    amount=transfer.amount,
                    network=network.value,
                    tx_id=transfer.tx_id,
                    now=self._clock.now(),
                )
                if outcome.credited:
                    scan.credited += 1
                else:
                    scan.already_credited += 1
            if batch.through_block is not None:
                # After the batch's credits, which committed one by one: a failure above
                # leaves the cursor where the last good batch put it.
                await self._store.save_cursor(network, batch.through_block, self._clock.now())
                await self._transaction.commit()
