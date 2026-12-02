"""Cloudflare Access seats over Cloudflare's API (paid-plans PP.1, S1).

Probed on the free Zero Trust plan on 2026-11-11 (multi-user G.D.5):

- ``GET /accounts/{id}/access/users`` lists every user of the organization,
  each with ``seat_uid``, ``access_seat``, ``gateway_seat`` and
  ``last_successful_login`` (``null`` for a user never signed in). A user holds a
  seat when either flag is true.
- ``PATCH /accounts/{id}/access/seats`` takes a JSON array of
  ``{seat_uid, access_seat, gateway_seat}``; both flags false frees the seat.
  The user is not removed: their next sign-in takes a seat again.

The token needs "Access: Audit Logs" Read and "Zero Trust: Seats" Edit. It
travels in the ``Authorization`` header only, so neither a URL nor an error
message here can carry it.

An answer this adapter cannot read is refused, never guessed: a short count
would leave the margin unkept with nothing in the log, and a full count blocks
every new sign-in before it reaches the app.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import httpx

from strategy_manager.identity.domain.access_seats import HeldSeat
from strategy_manager.shared.config import Settings

USERS_PATH = "/accounts/{account_id}/access/users"
SEATS_PATH = "/accounts/{account_id}/access/seats"

# The probe read 1000 users in one page. The pages are followed anyway, and a
# runaway is cut here rather than looping on an answer that never shortens.
_MAX_PAGES = 50


class AccessSeatsError(RuntimeError):
    """Cloudflare refused a call, or answered something this adapter cannot read."""


class CloudflareAccessSeats:
    def __init__(
        self,
        account_id: str,
        api_token: str,
        base_url: str,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
        per_page: int = 1000,
    ) -> None:
        self._account_id = account_id
        self._api_token = api_token
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._per_page = per_page

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_seconds,
            transport=self._transport,
            headers={"Authorization": f"Bearer {self._api_token}"},
        )

    async def held_seats(self) -> list[HeldSeat]:
        path = USERS_PATH.format(account_id=self._account_id)
        users: list[Any] = []
        async with self._client() as http:
            for page in range(1, _MAX_PAGES + 1):
                response = await http.get(path, params={"page": page, "per_page": self._per_page})
                body = _envelope(response, "listing the Access users")
                result = body.get("result")
                if not isinstance(result, list):
                    raise AccessSeatsError("listing the Access users: the result is not a list")
                users.extend(result)
                if len(result) < self._per_page:
                    break
            else:
                raise AccessSeatsError(
                    f"listing the Access users: still a full page after {_MAX_PAGES} pages"
                )
        total = _total_count(body)
        if total is not None and total != len(users):
            raise AccessSeatsError(
                f"listing the Access users: read {len(users)} of a total of {total}"
            )
        return [seat for seat in (_held_seat(user) for user in users) if seat is not None]

    async def free(self, seat_uids: Sequence[str]) -> None:
        if not seat_uids:
            return
        body = [
            {"seat_uid": seat_uid, "access_seat": False, "gateway_seat": False}
            for seat_uid in seat_uids
        ]
        async with self._client() as http:
            response = await http.patch(
                SEATS_PATH.format(account_id=self._account_id), json=body
            )
        _envelope(response, "freeing Access seats")


def access_seats_from_settings(settings: Settings) -> CloudflareAccessSeats | None:
    """The adapter, or ``None`` when the account or the token is not set."""
    if not settings.cloudflare_account_id or not settings.cloudflare_api_token:
        return None
    return CloudflareAccessSeats(
        account_id=settings.cloudflare_account_id,
        api_token=settings.cloudflare_api_token,
        base_url=settings.cloudflare_api_base_url,
        timeout_seconds=settings.cloudflare_timeout_seconds,
    )


def _envelope(response: httpx.Response, doing: str) -> dict[str, Any]:
    """The ``{success, errors, result}`` body of a successful call, or the refusal.

    The message names the status and Cloudflare's own error codes and messages,
    which never echo the token."""
    try:
        body = response.json()
    except ValueError:
        raise AccessSeatsError(
            f"{doing}: HTTP {response.status_code} with a body that is not JSON"
        ) from None
    if not isinstance(body, dict):
        raise AccessSeatsError(f"{doing}: HTTP {response.status_code} with an unexpected body")
    if response.status_code != httpx.codes.OK or body.get("success") is not True:
        raise AccessSeatsError(
            f"{doing}: HTTP {response.status_code}, errors {_errors(body.get('errors'))}"
        )
    return body


def _errors(errors: object) -> str:
    if not isinstance(errors, list) or not errors:
        return "none reported"
    return "; ".join(
        f"{error.get('code')} {error.get('message')}" if isinstance(error, dict) else str(error)
        for error in errors
    )


def _total_count(body: dict[str, Any]) -> int | None:
    info = body.get("result_info")
    if not isinstance(info, dict):
        return None
    total = info.get("total_count")
    return total if isinstance(total, int) else None


def _held_seat(user: object) -> HeldSeat | None:
    """The seat ``user`` holds, ``None`` when it holds none, or a refusal."""
    if not isinstance(user, dict):
        raise AccessSeatsError("an Access user is not an object")
    access, gateway = user.get("access_seat"), user.get("gateway_seat")
    if not isinstance(access, bool) or not isinstance(gateway, bool):
        raise AccessSeatsError("an Access user has no readable seat flags")
    if not access and not gateway:
        return None
    seat_uid, email = user.get("seat_uid"), user.get("email")
    if not isinstance(seat_uid, str) or not seat_uid:
        raise AccessSeatsError("an Access user holding a seat has no seat_uid")
    if not isinstance(email, str) or not email:
        raise AccessSeatsError("an Access user holding a seat has no e-mail")
    return HeldSeat(
        seat_uid=seat_uid, email=email, last_sign_in=_sign_in(user.get("last_successful_login"))
    )


def _sign_in(raw: object) -> datetime | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise AccessSeatsError("an Access user's last sign-in is not a date")
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        raise AccessSeatsError("an Access user's last sign-in is not a date") from None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
