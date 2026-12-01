"""``CloudflareAccessSeats``: the Access seat adapter (paid-plans PP.1, S1).

Shapes from the seat API probed on 2026-11-11: ``GET /accounts/{id}/access/users``
lists every user with ``seat_uid``, ``access_seat``, ``gateway_seat`` and
``last_successful_login``; ``PATCH /accounts/{id}/access/seats`` takes a JSON array
of ``{seat_uid, access_seat, gateway_seat}``. An answer the adapter cannot read is
refused, never guessed: a short count would leave the margin unkept in silence.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from strategy_manager.identity.domain.access_seats import HeldSeat
from strategy_manager.identity.infrastructure.cloudflare_access_seats import (
    AccessSeatsError,
    CloudflareAccessSeats,
    access_seats_from_settings,
)
from strategy_manager.shared.config import Settings

TOKEN = "test-token-not-a-real-one"
ACCOUNT = "acc-1"
BASE = "https://cloudflare.test/client/v4"


def _user(
    n: int,
    *,
    access: Any = True,
    gateway: Any = False,
    login: str | None = "2026-11-20T10:00:00Z",
    **overrides: Any,
) -> dict[str, Any]:
    user: dict[str, Any] = {
        "id": f"id-{n}",
        "email": f"user{n}@example.com",
        "seat_uid": f"seat-{n}",
        "access_seat": access,
        "gateway_seat": gateway,
        "last_successful_login": login,
    }
    user.update(overrides)
    return user


def _ok(result: Any, **extra: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "errors": [], "result": result, **extra})


class Recorder:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self._respond = respond
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


def _adapter(recorder: Recorder, per_page: int = 1000) -> CloudflareAccessSeats:
    return CloudflareAccessSeats(
        account_id=ACCOUNT,
        api_token=TOKEN,
        base_url=BASE,
        timeout_seconds=5.0,
        transport=httpx.MockTransport(recorder),
        per_page=per_page,
    )


async def test_the_seats_held_are_read_with_the_token_and_their_sign_in() -> None:
    recorder = Recorder(
        lambda _: _ok(
            [
                _user(1, login="2026-11-20T10:00:00Z"),
                _user(2, access=False, gateway=True, login="2026-11-21T08:30:00.123456+00:00"),
                _user(3, access=False, gateway=False),
                _user(4, login=None),
            ]
        )
    )

    held = await _adapter(recorder).held_seats()

    assert held == [
        HeldSeat("seat-1", "user1@example.com", datetime(2026, 11, 20, 10, 0, tzinfo=UTC)),
        HeldSeat(
            "seat-2", "user2@example.com", datetime(2026, 11, 21, 8, 30, 0, 123456, tzinfo=UTC)
        ),
        HeldSeat("seat-4", "user4@example.com", None),
    ]
    [request] = recorder.requests
    assert request.method == "GET"
    assert request.url.path == "/client/v4/accounts/acc-1/access/users"
    assert request.url.params["page"] == "1"
    assert request.url.params["per_page"] == "1000"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_a_sign_in_without_a_zone_is_read_as_utc() -> None:
    recorder = Recorder(lambda _: _ok([_user(1, login="2026-11-20T10:00:00")]))

    [seat] = await _adapter(recorder).held_seats()

    assert seat.last_sign_in == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


async def test_every_page_is_read() -> None:
    pages = {"1": [_user(1), _user(2)], "2": [_user(3)]}
    recorder = Recorder(lambda request: _ok(pages[request.url.params["page"]]))

    held = await _adapter(recorder, per_page=2).held_seats()

    assert [seat.seat_uid for seat in held] == ["seat-1", "seat-2", "seat-3"]
    assert [r.url.params["page"] for r in recorder.requests] == ["1", "2"]


async def test_pages_that_never_end_are_refused_instead_of_followed_for_ever() -> None:
    recorder = Recorder(lambda _: _ok([_user(1)]))

    with pytest.raises(AccessSeatsError, match="full page"):
        await _adapter(recorder, per_page=1).held_seats()

    assert len(recorder.requests) == 50


async def test_a_count_short_of_the_reported_total_is_refused() -> None:
    recorder = Recorder(lambda _: _ok([_user(1)], result_info={"total_count": 2}))

    with pytest.raises(AccessSeatsError, match="total"):
        await _adapter(recorder).held_seats()


@pytest.mark.parametrize(
    "user",
    [
        _user(1, seat_uid=None),
        _user(1, access="yes"),
        _user(1, gateway=None),
        _user(1, email=None),
        _user(1, login="last tuesday"),
    ],
    ids=["no-seat-uid", "access-not-bool", "gateway-not-bool", "no-email", "bad-date"],
)
async def test_a_user_the_adapter_cannot_read_is_refused(user: dict[str, Any]) -> None:
    recorder = Recorder(lambda _: _ok([user]))

    with pytest.raises(AccessSeatsError):
        await _adapter(recorder).held_seats()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, json={"success": False, "errors": [{"code": 10000, "message": "no"}]}),
        httpx.Response(200, json={"success": False, "errors": [{"code": 7003, "message": "x"}]}),
        httpx.Response(200, json={"success": True, "result": {"not": "a list"}}),
        httpx.Response(200, text="<html>gateway</html>"),
    ],
    ids=["http-403", "success-false", "result-not-a-list", "not-json"],
)
async def test_an_answer_the_adapter_cannot_read_is_refused_without_the_token(
    response: httpx.Response,
) -> None:
    recorder = Recorder(lambda _: response)

    with pytest.raises(AccessSeatsError) as raised:
        await _adapter(recorder).held_seats()

    assert TOKEN not in str(raised.value)


async def test_freeing_sends_every_seat_in_one_patch() -> None:
    recorder = Recorder(lambda _: _ok([]))

    await _adapter(recorder).free(["seat-7", "seat-9"])

    [request] = recorder.requests
    assert request.method == "PATCH"
    assert request.url.path == "/client/v4/accounts/acc-1/access/seats"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == [
        {"seat_uid": "seat-7", "access_seat": False, "gateway_seat": False},
        {"seat_uid": "seat-9", "access_seat": False, "gateway_seat": False},
    ]


async def test_freeing_nothing_sends_nothing() -> None:
    recorder = Recorder(lambda _: _ok([]))

    await _adapter(recorder).free([])

    assert recorder.requests == []


async def test_a_refused_free_raises_without_the_token() -> None:
    recorder = Recorder(
        lambda _: httpx.Response(
            200, json={"success": False, "errors": [{"code": 10000, "message": "denied"}]}
        )
    )

    with pytest.raises(AccessSeatsError, match="10000") as raised:
        await _adapter(recorder).free(["seat-7"])

    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize(
    ("account", "token"), [("", TOKEN), (ACCOUNT, ""), ("", "")]
)
def test_without_an_account_and_a_token_there_is_no_adapter(account: str, token: str) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        cloudflare_account_id=account,
        cloudflare_api_token=token,
        cloudflare_api_base_url=BASE,
        cloudflare_timeout_seconds=5.0,
    )

    assert access_seats_from_settings(settings) is None


def test_with_both_there_is_an_adapter() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        cloudflare_account_id=ACCOUNT,
        cloudflare_api_token=TOKEN,
        cloudflare_api_base_url=BASE,
        cloudflare_timeout_seconds=5.0,
    )

    assert isinstance(access_seats_from_settings(settings), CloudflareAccessSeats)
