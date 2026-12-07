"""What the notifications feed needs from the rest of the system, as its own ports
(panel-redesign RD.5a). Each port answers ONE source in the shape this module
reads; the adapters (``infrastructure/``) fill them from the other modules' own
reads, and none of them calls an exchange.

Every port but the discrepancies' is the signed-in user's own rows (multi-user
design AD8). The discrepancies' is the whole system's, and the use case asks it
for an admin only.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ClosedFacts:
    """How an operation ended. ``close_cause`` is the trades read's own
    (``SIGNAL``, ``MANUAL_CLOSE``, ``STOP_FIRED``, ...)."""

    closed_at: datetime
    exit_price: Decimal | None
    pnl: Decimal
    close_cause: str


@dataclass(frozen=True, slots=True)
class OperationFacts:
    """One operation of the user, open or closed, live or rehearsal.
    ``opened_at`` is ``None`` when its opening instant is unknown. ``leverage`` is
    what the opening attempt recorded; ``None`` for spot or when absent."""

    allocation_id: UUID
    strategy_id: UUID | None
    strategy_name: str | None
    exchange: str
    venue: str
    currency: str
    pair: str | None
    side: str | None
    rehearsal: bool
    opened_at: datetime | None
    entry_price: Decimal | None
    leverage: Decimal | None
    closed: ClosedFacts | None


class OperationSourcePort(Protocol):
    async def operations(self, user_id: UUID) -> Sequence[OperationFacts]: ...


@dataclass(frozen=True, slots=True)
class RefusalFacts:
    """One refused opening the safety events recorded. ``kind`` is the event's kind
    (``OPENING_REFUSED_LEVERAGE_CAP``, ...); ``symbol`` is as stored."""

    event_id: UUID
    kind: str
    strategy_id: UUID
    strategy_name: str
    exchange: str
    venue: str
    symbol: str
    occurred_at: datetime
    detail: dict[str, str] = field(default_factory=dict)


class RefusalSourcePort(Protocol):
    async def refusals(self, user_id: UUID) -> Sequence[RefusalFacts]: ...


@dataclass(frozen=True, slots=True)
class NoticeFacts:
    """One rejected delivery. There is no free text on it: the delivery's own
    ``outcome_detail`` carries ids and is never read."""

    delivery_id: UUID
    reason: str
    strategy_id: UUID
    strategy_name: str
    exchange: str
    venue: str
    currency: str
    symbol: str
    decided_at: datetime


class NoticeSourcePort(Protocol):
    async def notices(
        self, user_id: UUID, reasons: Collection[str]
    ) -> Sequence[NoticeFacts]:
        """The user's ``REJECTED`` deliveries whose reason is one of ``reasons``."""
        ...


@dataclass(frozen=True, slots=True)
class LoweredSeatFacts:
    """One seat of the user an author's wider stop lowered to the new cap
    (panel-redesign RD.9a): the leverage it had and the one it has now."""

    event_id: UUID
    strategy_id: UUID
    strategy_name: str
    old_leverage: int
    new_leverage: int
    occurred_at: datetime


class LoweredSeatSourcePort(Protocol):
    async def lowered(self, user_id: UUID) -> Sequence[LoweredSeatFacts]:
        """The user's own lowered seats, and nobody else's."""
        ...


@dataclass(frozen=True, slots=True)
class ManualPositionFacts:
    """One difference between the user's exchange account and the ledger that the user
    made by hand, with no sign of a system fault (manual-trading S3, S7): a position no
    strategy opened (``kind`` ``NO_MATCHING_ALLOCATION``) or a reduction of one
    (``AMBIGUOUS_PARTIAL_REDUCE``). ``occurred_at`` is when the reconciliation confirmed it."""

    discrepancy_id: UUID
    exchange: str
    venue: str
    currency: str
    symbol: str
    kind: str
    occurred_at: datetime


class ManualPositionSourcePort(Protocol):
    async def manual_positions(self, user_id: UUID) -> Sequence[ManualPositionFacts]:
        """The user's own open ones, and nobody else's. None while the reconciliation
        reads ``dry_run`` (the same rule as the discrepancies'), and none once the
        row has resolved."""
        ...


@dataclass(frozen=True, slots=True)
class VenueMismatchFacts:
    """One confirmed difference between the user's exchange account and the ledger that
    needs the owner (manual-trading MT.5b), whatever its kind or reason: the administrator
    has been told. ``occurred_at`` is when the reconciliation confirmed it."""

    discrepancy_id: UUID
    exchange: str
    venue: str
    currency: str
    symbol: str
    occurred_at: datetime


class VenueMismatchSourcePort(Protocol):
    async def venue_mismatches(self, user_id: UUID) -> Sequence[VenueMismatchFacts]:
        """The user's own rows that need the owner, and nobody else's. None while the
        reconciliation reads ``dry_run``, and none once the row has resolved."""
        ...


@dataclass(frozen=True, slots=True)
class ReconciledCloseFacts:
    """One position of the user's the system closed in its own books because the venue had
    closed it outside the system, at an estimated price (manual-trading MT.5a). ``attempt_id``
    is the closing attempt (one per allocation); ``occurred_at`` is the instant the flat venue
    was first observed; ``side`` is the direction of the position that was closed, ``LONG`` or
    ``SHORT``; ``price_source`` says where the price came from, ``candle`` or ``mark``."""

    attempt_id: UUID
    strategy_id: UUID
    strategy_name: str
    exchange: str
    venue: str
    currency: str
    symbol: str
    side: str
    price: Decimal
    price_source: str
    occurred_at: datetime


class ReconciledCloseSourcePort(Protocol):
    async def reconciled_closes(self, user_id: UUID) -> Sequence[ReconciledCloseFacts]:
        """The user's own reconciled closes, and nobody else's. Not silenced by the DRY_RUN
        brake: they are facts already in the ledger."""
        ...


@dataclass(frozen=True, slots=True)
class DiscrepancyFacts:
    discrepancy_id: UUID
    exchange: str
    venue: str
    currency: str
    symbol: str
    kind: str
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class DiscrepancyReading:
    """The confirmed discrepancies that need the owner's decision. ``dry_run`` is
    the reading's own: true under the brake and when the scan skips every user,
    and then nothing is being compared for anyone."""

    dry_run: bool
    needs_owner: tuple[DiscrepancyFacts, ...] = ()


class DiscrepancySourcePort(Protocol):
    async def needs_owner(self) -> DiscrepancyReading: ...


@dataclass(frozen=True, slots=True)
class AlertExpiryFacts:
    """One strategy of the user's whose TradingView alert has an expiry date the author wrote
    down (manual-trading MT.1). Only strategies not archived."""

    strategy_id: UUID
    strategy_name: str
    expires_on: date


@dataclass(frozen=True, slots=True)
class PlanLapseFacts:
    """A user whose stored plan is a paid one (paid-plans PP.4): the plan and the date it
    runs until. Whether that date has passed is the notices' own arithmetic, so a renewal
    or a move to Free simply stops producing them."""

    plan: str
    plan_until: datetime


class PlanLapseSourcePort(Protocol):
    async def plan_lapse(self, user_id: UUID) -> PlanLapseFacts | None:
        """The stored paid plan and its date; ``None`` for Free and for a deleted account."""
        ...


@dataclass(frozen=True, slots=True)
class PurchaseFacts:
    """The plan a payment bought in the instant it arrived (paid-plans PP.5c): which plan and
    period, until when it now runs, and the balance left after drawing its price."""

    plan: str
    period: str
    plan_until: datetime
    balance: Decimal


@dataclass(frozen=True, slots=True)
class PaymentFacts:
    """One payment credited to the user (paid-plans PP.5c, S8): a row of the ledger.

    ``balance`` is the balance right after the payment alone. ``armed_*`` is the purchase that
    was armed when it arrived and what that purchase costs, ``None`` when nothing was armed;
    ``bought`` is what the payment bought, ``None`` when it bought nothing."""

    payment_id: UUID
    occurred_at: datetime
    network: str
    amount: Decimal
    balance: Decimal
    armed_plan: str | None = None
    armed_period: str | None = None
    armed_price: Decimal | None = None
    bought: PurchaseFacts | None = None


class PaymentSourcePort(Protocol):
    async def payments(self, user_id: UUID) -> Sequence[PaymentFacts]:
        """The user's own payments, and nobody else's; none for a deleted account."""
        ...


@dataclass(frozen=True, slots=True)
class RenewalFacts:
    """One automatic renewal, done or not (paid-plans PP.5d, D24): a row of the ledger the
    renewal job wrote, read as it was written.

    Done: ``price`` is what was drawn, ``balance`` what was left, ``plan_until`` the new date.
    Not done: ``price`` is what the renewal would have drawn, ``balance`` the balance that did
    not cover it, ``plan_until`` the date that was tried."""

    entry_id: UUID
    occurred_at: datetime
    done: bool
    plan: str
    period: str
    price: Decimal
    balance: Decimal
    plan_until: datetime


class RenewalSourcePort(Protocol):
    async def renewals(self, user_id: UUID) -> Sequence[RenewalFacts]:
        """The user's own automatic renewals, and nobody else's; none for a deleted
        account."""
        ...


class AlertExpirySourcePort(Protocol):
    async def alert_expiries(self, user_id: UUID) -> Sequence[AlertExpiryFacts]:
        """The strategies ``user_id`` AUTHORED, not archived, with an expiry date, and nobody
        else's: a subscriber is told nothing about an author's alert."""
        ...
