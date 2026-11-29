"""``AnnounceNeedsOwner``: tells the owner, in one ERROR record, about the
open CONFIRMED discrepancies that need them (design.md PR 15 addendum § E;
owner decision 66 Q3 and Q4, 2026-10-16).

The record names pool, symbol, kind, reason code with its fixed phrase and
discrepancy id -- never a quantity, a price or a fee.

**The throttle key stays one key.** The alert bridge throttles per (logger
name, ``record.msg``), the message TEMPLATE. The announcement's template is a
constant and the whole list of items, reasons included, is its single
argument, so a reason never mints a new throttle key.

**Once per start of the worker.** What was announced is process-scoped and
module-level, for the reason ``booking_prepare_handler._SkipAnnouncement``
gives: ``main.py`` builds a fresh handler (and so a fresh use case) for every
job. An id that stops needing the owner is dropped from it, so a recurrence
is announced again.

The module's own ``strategy_manager.reconciliation...`` logger is used on
purpose: it must never sit under ``strategy_manager.alerts``, which the bridge
drops.
"""

import logging
from collections.abc import MutableMapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from strategy_manager.reconciliation.application.confirmed_row import (
    fault_sign_ids,
    to_confirmed_row,
)
from strategy_manager.reconciliation.application.ports import (
    ApprovedObservationsPort,
    DiscrepancyRecord,
    DiscrepancyRepositoryPort,
    FaultSignsPort,
)
from strategy_manager.reconciliation.domain.attention import (
    AttentionGroup,
    NeedsOwnerReason,
    sort_confirmed,
)
from strategy_manager.reconciliation.domain.booking import BOOKING_REFUSAL_PHRASES, BookingRefusal
from strategy_manager.reconciliation.domain.discrepancy import (
    DiscrepancyKind,
    DiscrepancyStatus,
)
from strategy_manager.shared.application.ports import ClockPort

logger = logging.getLogger(__name__)

#: One constant template per record kind (design § E). They MUST differ, or
#: the bridge's per-template throttle folds a reminder into an announcement.
ANNOUNCEMENT_TEMPLATE = "confirmed discrepancies need the owner: %s"
REMINDER_TEMPLATE = "reminder: %d confirmed discrepancies still need the owner: %s"
#: Logged at INFO, in each run that routes a row to its own user (MT.2, MT.5b): the
#: only trace of an orphan or a reduction that no operator surface lists.
ROUTED_TO_USERS_TEMPLATE = (
    "%d confirmed discrepancies with no sign of a system fault were left to their "
    "own users, not announced: %s"
)

_NOT_BOOKABLE_PHRASE = "the venue difference is of a kind this system never books"
_REASON_UNKNOWN_PHRASE = "see the worker log"


@dataclass(slots=True)
class _Memory:
    announced: set[UUID] = field(default_factory=set)
    last_notice_at: datetime | None = None


_memory = _Memory()


def reset_announcements() -> None:
    """For tests, which must not inherit another test's announcements."""

    _memory.announced.clear()
    _memory.last_notice_at = None


@dataclass(frozen=True, slots=True)
class _Item:
    discrepancy_id: UUID
    text: str


def _reason(
    reason: NeedsOwnerReason,
    discrepancy_id: UUID,
    kind: DiscrepancyKind,
    known: MutableMapping[UUID, BookingRefusal],
) -> tuple[str, str]:
    """The code and the fixed English phrase of one NEEDS_OWNER item."""

    if reason is NeedsOwnerReason.NOT_BOOKABLE:
        # Design § E: "NOT_BOOKABLE with the kind".
        return NeedsOwnerReason.NOT_BOOKABLE.value, f"{_NOT_BOOKABLE_PHRASE}: {kind.value}"
    refusal = known.get(discrepancy_id)
    if refusal is None:
        return NeedsOwnerReason.REASON_UNKNOWN.value, _REASON_UNKNOWN_PHRASE
    return refusal.value, BOOKING_REFUSAL_PHRASES[refusal]


def _item(
    row: DiscrepancyRecord, reason: NeedsOwnerReason, known: MutableMapping[UUID, BookingRefusal]
) -> _Item:
    code, phrase = _reason(reason, row.id, row.kind, known)
    text = (
        f"{row.exchange}/{row.venue}/{row.settlement_currency} {row.symbol} {row.kind.value}: "
        f"{code} ({phrase}) [{row.id}]"
    )
    return _Item(row.id, text)


class AnnounceNeedsOwner:
    def __init__(
        self,
        discrepancies: DiscrepancyRepositoryPort,
        approved: ApprovedObservationsPort,
        clock: ClockPort,
        grace_seconds: int,
        reminder_seconds: int,
        fault_signs: FaultSignsPort,
        reconciled_close_grace_seconds: int | None = None,
    ) -> None:
        """``reconciled_close_grace_seconds`` (manual-trading MT.5a): as on ``ReadConfirmed``,
        the admin hears of a flat futures venue only after that grace plus 15 minutes."""
        self._fault_signs = fault_signs
        self._discrepancies = discrepancies
        self._approved = approved
        self._clock = clock
        self._grace = timedelta(seconds=grace_seconds)
        self._reconciled_close_grace = (
            None
            if reconciled_close_grace_seconds is None
            else timedelta(seconds=reconciled_close_grace_seconds)
        )
        self._reminder = timedelta(seconds=reminder_seconds)

    async def run(self, last_reason_by_discrepancy: MutableMapping[UUID, BookingRefusal]) -> None:
        rows = await self._discrepancies.list_discrepancies(
            status=DiscrepancyStatus.CONFIRMED, open_only=True
        )
        open_ids = {row.id for row in rows}
        # A discrepancy that is no longer open has no reason worth keeping.
        for stale in [i for i in last_reason_by_discrepancy if i not in open_ids]:
            del last_reason_by_discrepancy[stale]

        approved = await self._approved.approved_observations([row.id for row in rows])
        now = self._clock.now()

        # A failed read raises: "no sign of a fault" is not a fallback, because it
        # would send a real fault to its user and to nobody else.
        signs = await fault_sign_ids(self._fault_signs, rows)

        needing: list[_Item] = []
        user_only: list[UUID] = []
        for row in rows:
            attention = sort_confirmed(
                to_confirmed_row(row, approved.get(row.id, ()), row.id in signs),
                now,
                self._grace,
                self._reconciled_close_grace,
            )
            if attention is not None and attention.group is AttentionGroup.USER_ONLY:
                user_only.append(row.id)
                continue
            if (
                attention is None
                or attention.group is not AttentionGroup.NEEDS_OWNER
                or attention.reason is None
            ):
                continue
            needing.append(_item(row, attention.reason, last_reason_by_discrepancy))

        if user_only:
            # No operator is told, so the trace is here: a real orphan sent
            # this way by mistake would otherwise vanish without a line. Ids
            # only, never an e-mail, a quantity or a price.
            logger.info(ROUTED_TO_USERS_TEMPLATE, len(user_only), ", ".join(map(str, user_only)))

        # An id that stopped needing the owner is forgotten, so a recurrence
        # is announced anew (decision 66 Q4: once per start, per discrepancy).
        _memory.announced &= {item.discrepancy_id for item in needing}

        new = [item for item in needing if item.discrepancy_id not in _memory.announced]
        if new:
            logger.error(ANNOUNCEMENT_TEMPLATE, "; ".join(item.text for item in new))
            _memory.announced.update(item.discrepancy_id for item in new)
            _memory.last_notice_at = now
            return

        # The daily reminder: while anything needs the owner, at most one
        # ERROR per interval lists every such item, timed from the process's
        # last announcement or reminder. Its template is its OWN constant so
        # the bridge's throttle cannot fold it into an announcement made in
        # the same window (K row 9).
        if (
            needing
            and _memory.last_notice_at is not None
            and now - _memory.last_notice_at >= self._reminder
        ):
            logger.error(REMINDER_TEMPLATE, len(needing), "; ".join(i.text for i in needing))
            _memory.last_notice_at = now
