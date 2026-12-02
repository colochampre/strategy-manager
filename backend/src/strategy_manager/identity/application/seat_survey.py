"""The seat survey the margin job keeps (paid-plans PP.2, D8).

The margin job already reads the Access seats every few minutes, so it keeps what it
read: per user, whether they hold a seat, and for a seat lost, when and why. ``/users``
reads that, so the API never calls Cloudflare.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Protocol

from strategy_manager.identity.domain.access_seats import HeldSeat, SeatLostReason


def normalized(email: str) -> str:
    """The key seats and users are matched by."""
    return email.strip().lower()


class SeatSurveyPort(Protocol):
    async def plan_ranks(self, now: datetime) -> Mapping[str, int]:
        """Each non-deleted user's plan-in-force rank by normalized e-mail: ``0`` for
        Free, higher for a plan that pays more."""
        ...

    async def previously_held(self) -> frozenset[str]:
        """The normalized e-mails of the users whose stored seat is held."""
        ...

    async def record(
        self,
        *,
        observed_at: datetime,
        held: Sequence[HeldSeat],
        lost: Mapping[str, SeatLostReason],
    ) -> None:
        """Stores one survey: ``held`` are the seats Cloudflare reports held now (their
        holder's seat is held, loss cleared), ``lost`` maps a normalized e-mail to why
        a seat held before is gone. A user in neither who has no stored seat gets one,
        not held, with no date or reason. The survey as a whole stores when it was
        observed and how many seats ``held`` has."""
        ...
