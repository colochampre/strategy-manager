"""Which Cloudflare Access seats to free to keep a margin (paid-plans S1, D4).

Access admits a fixed number of seats, and once every one is held a new sign-in
is blocked before it reaches the app, paying or not. Freeing a seat does not
remove the user: their next sign-in takes a seat again. So the margin is kept
ahead of time, by freeing the seats held beyond ``limit - margin``.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

# Sorts before any real sign-in, so a seat never signed into is freed first.
_NEVER = datetime.min.replace(tzinfo=UTC)


class InvalidSeatMarginError(ValueError):
    pass


class SeatLostReason(StrEnum):
    """Why a seat held at the previous survey is gone (paid-plans D8): the margin job
    freed it, or it went without the job freeing it."""

    MARGIN = "MARGIN"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True, slots=True)
class UserSeat:
    """What the last survey stored of one user's seat. ``lost_at`` and ``lost_reason``
    are both set or both ``None``, and ``None`` while the seat is held."""

    held: bool
    lost_at: datetime | None
    lost_reason: SeatLostReason | None


@dataclass(frozen=True, slots=True)
class HeldSeat:
    """One user holding an Access seat. ``last_sign_in`` is timezone-aware, or
    ``None`` for a seat Cloudflare reports no successful sign-in for."""

    seat_uid: str
    email: str
    last_sign_in: datetime | None


def seats_to_free(
    held: Iterable[HeldSeat],
    *,
    limit: int,
    margin: int,
    freed_last: frozenset[str],
    ranks: Mapping[str, int] | None = None,
) -> tuple[HeldSeat, ...]:
    """The seats to free so that ``margin`` of ``limit`` stay free.

    Free users' seats go before paying users' (D4): ``ranks`` maps an e-mail to its
    plan's rank, higher for a plan that pays more, and an e-mail it does not name
    counts as Free (rank 0). Within a rank, oldest sign-in first, a seat never
    signed into counting as the oldest. The seats of ``freed_last`` (e-mails,
    compared without case) go only after every other one. A margin not below the
    limit is refused: it would free them all.
    """
    if margin < 0 or margin >= limit:
        raise InvalidSeatMarginError("the seat margin must be at least 0 and below the limit")
    seats = list(held)
    excess = len(seats) - (limit - margin)
    if excess <= 0:
        return ()
    last = {email.strip().lower() for email in freed_last}
    rank = ranks or {}

    def order(seat: HeldSeat) -> tuple[bool, int, datetime, str]:
        email = seat.email.strip().lower()
        return (
            email in last,
            rank.get(email, 0),
            seat.last_sign_in or _NEVER,
            seat.seat_uid,
        )

    return tuple(sorted(seats, key=order)[:excess])
