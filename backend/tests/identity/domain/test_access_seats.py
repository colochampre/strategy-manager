"""Which Access seats the margin job frees (paid-plans S1, D4).

Cloudflare Access admits a fixed number of seats, and a sign-in on a full count
is blocked before it reaches the app, so the margin is kept ahead of time: the
seats held beyond ``limit - margin`` are freed, oldest sign-in first.
"""

from datetime import UTC, datetime, timedelta

import pytest

from strategy_manager.identity.domain.access_seats import (
    HeldSeat,
    InvalidSeatMarginError,
    seats_to_free,
)

BASE = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def _seat(n: int, *, days_ago: int | None = None, email: str | None = None) -> HeldSeat:
    return HeldSeat(
        seat_uid=f"seat-{n}",
        email=email or f"user{n}@example.com",
        last_sign_in=None if days_ago is None else BASE - timedelta(days=days_ago),
    )


def _held(count: int) -> list[HeldSeat]:
    """``count`` seats, ``seat-0`` signed in most recently and each next one a day earlier."""
    return [_seat(n, days_ago=n) for n in range(count)]


def _uids(seats: tuple[HeldSeat, ...]) -> list[str]:
    return [seat.seat_uid for seat in seats]


def test_nothing_is_freed_while_the_margin_is_free() -> None:
    assert seats_to_free(_held(48), limit=50, margin=2, freed_last=frozenset()) == ()


def test_one_seat_into_the_margin_frees_the_oldest_sign_in() -> None:
    freed = seats_to_free(_held(49), limit=50, margin=2, freed_last=frozenset())

    assert _uids(freed) == ["seat-48"]


def test_a_full_count_frees_as_many_as_the_margin_oldest_first() -> None:
    freed = seats_to_free(_held(50), limit=50, margin=2, freed_last=frozenset())

    assert _uids(freed) == ["seat-49", "seat-48"]


def test_a_seat_never_signed_into_counts_as_the_oldest() -> None:
    held = [*_held(48), _seat(99, days_ago=None)]

    freed = seats_to_free(held, limit=50, margin=2, freed_last=frozenset())

    assert _uids(freed) == ["seat-99"]


def test_the_admins_seat_is_freed_last_whatever_its_sign_in() -> None:
    held = [*_held(48), _seat(99, days_ago=400, email="Admin@Example.com")]

    freed = seats_to_free(held, limit=50, margin=2, freed_last=frozenset({"admin@example.com"}))

    assert _uids(freed) == ["seat-47"]


def test_the_margin_is_kept_whatever_order_cloudflare_lists_the_seats_in() -> None:
    freed = seats_to_free(
        list(reversed(_held(50))), limit=50, margin=2, freed_last=frozenset()
    )

    assert _uids(freed) == ["seat-49", "seat-48"]


@pytest.mark.parametrize("margin", [50, 51])
def test_a_margin_not_below_the_limit_is_refused(margin: int) -> None:
    """It would free every seat, the admin's included."""
    with pytest.raises(InvalidSeatMarginError):
        seats_to_free(_held(3), limit=50, margin=margin, freed_last=frozenset())


def test_a_negative_margin_is_refused() -> None:
    with pytest.raises(InvalidSeatMarginError):
        seats_to_free(_held(3), limit=50, margin=-1, freed_last=frozenset())


# --- the plan comes before the sign-in (paid-plans PP.2, D4) -----------------------


def test_a_free_seat_is_freed_before_a_paying_one_with_an_older_sign_in() -> None:
    """The Pro holder signed in longest ago, but pays: the Free holders go first."""
    held = [_seat(n, days_ago=n + 1) for n in range(47)]
    held.append(_seat(98, days_ago=300, email="pro@example.com"))
    held.append(_seat(99, days_ago=2, email="free@example.com"))
    held.append(_seat(100, days_ago=1, email="free2@example.com"))

    freed = seats_to_free(
        held,
        limit=50,
        margin=2,
        freed_last=frozenset(),
        ranks={"pro@example.com": 1},
    )

    assert _uids(freed) == ["seat-46", "seat-45"]


def test_within_a_plan_the_oldest_sign_in_goes_first_and_a_never_signed_in_seat_leads() -> None:
    held = [
        _seat(1, days_ago=5, email="a@example.com"),
        _seat(2, days_ago=50, email="b@example.com"),
        _seat(3, days_ago=None, email="c@example.com"),
        _seat(4, days_ago=1, email="d@example.com"),
    ]

    freed = seats_to_free(
        held,
        limit=4,
        margin=3,
        freed_last=frozenset(),
        ranks={"a@example.com": 1, "b@example.com": 1, "c@example.com": 1},
    )

    # one seat may stay: the Free user d is freed first, then the paying ones, never-signed-in first
    assert _uids(freed) == ["seat-4", "seat-3", "seat-2"]


def test_the_admin_is_freed_after_the_paying_users() -> None:
    held = [
        _seat(1, days_ago=1, email="pro@example.com"),
        _seat(2, days_ago=400, email="admin@example.com"),
        _seat(3, days_ago=2, email="premium@example.com"),
    ]

    freed = seats_to_free(
        held,
        limit=4,
        margin=3,
        freed_last=frozenset({"admin@example.com"}),
        ranks={"pro@example.com": 1, "premium@example.com": 2},
    )

    assert _uids(freed) == ["seat-1", "seat-3"]


def test_a_seat_whose_email_matches_no_rank_counts_as_free() -> None:
    held = [
        _seat(1, days_ago=100, email="Known@Example.com"),
        _seat(2, days_ago=1, email="stranger@example.com"),
    ]

    freed = seats_to_free(
        held, limit=2, margin=1, freed_last=frozenset(), ranks={"known@example.com": 1}
    )

    assert _uids(freed) == ["seat-2"]
