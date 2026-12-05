"""Every ``/api`` route requires the admin, except ``/api/me`` and the routes
scoped to the signed-in user (multi-user design AD1; tasks.md A.7, B.6).

A route open to any signed-in user must answer that user's own rows only (owner
decision 16), so the set that skips ``require_admin`` is listed explicitly and
every other route keeps it. The strategies routes and the pair catalogue joined that
set in PR D (AD8, decision 23): any signed-in user authors, scoped to their own.
This reads the routes the app actually serves, so a
router added later without the guard fails here, not in production.

The sign-up gate (``require_complete_profile``, public-site LS4) is placed the same
way: every route a user reaches that writes is listed either as gated or as a way
in or out, and the walk checks both lists against the app.

``/webhook/tradingview`` and ``/health`` stay outside Access entirely: TradingView
cannot sign in, and rule 3 must not depend on Cloudflare.
"""

import re
from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient

from strategy_manager.identity.infrastructure.dependencies import (
    FORBIDDEN_DETAIL,
    UNAUTHORIZED_DETAIL,
    current_user,
    require_admin,
    require_complete_profile,
    verified_email,
)
from strategy_manager.main import create_app
from tests.identity_auth import FORGED_HEADERS, OTHER_HEADERS, sign_in_as_admin

OPEN_TO_ANY_USER = {
    "/api/me",
    "/api/me/mode",
    "/api/me/display-name",
    "/api/me/profile",
    "/api/me/profile/name",
    "/api/me/acceptance",
    "/api/me/plan",
    "/api/me/plan/choice",
    "/api/me/billing",
    "/api/me/billing/purchase",
    "/api/me/billing/move-up",
    "/api/me/billing/renewal",
    "/api/me/billing/deposit-address",
}
#: Owner decision 16: the routes any signed-in user reaches, each answering that
#: user's own rows only. Listed explicitly, so a new route cannot join the set by
#: forgetting ``require_admin``: it fails the first test below instead.
SCOPED_TO_THE_SIGNED_IN_USER = {
    ("PUT", "/api/credentials/{exchange}"),
    ("GET", "/api/credentials"),
    ("DELETE", "/api/credentials/{exchange}"),
    ("GET", "/api/pools"),
    ("GET", "/api/performance/pools/{exchange}/{venue}/{ccy}"),
    ("GET", "/api/performance/strategies/{strategy_id}"),
    ("GET", "/api/performance/strategies/{strategy_id}/trades"),
    ("GET", "/api/performance/strategies/{strategy_id}/trades/{allocation_id}/fills"),
    # My trades (panel-redesign RD.4a): the user's own closed operations, every pool.
    ("GET", "/api/performance/trades"),
    # Skipped openings (SO.2): the signed-in user's own deliveries in their own pool; any
    # other pool is 404.
    ("GET", "/api/openings/pools/{exchange}/{venue}/{ccy}"),
    ("GET", "/api/positions/open"),
    # Close now (SS.9): only the signed-in user's own allocation; any other is 404.
    ("POST", "/api/positions/{allocation_id}/close"),
    # Safety events (SS.10): the signed-in user's own, an admin's included.
    ("GET", "/api/safety-events"),
    # Notifications (panel-redesign RD.5a): the signed-in user's own feed, an admin's
    # included; the discrepancy items are the admin's, decided inside the read.
    ("GET", "/api/notifications"),
    ("GET", "/api/notifications/unseen"),
    ("POST", "/api/subscriptions"),
    ("GET", "/api/subscriptions"),
    ("GET", "/api/subscriptions/held"),
    ("POST", "/api/subscriptions/{subscription_id}/leave"),
    ("PATCH", "/api/subscriptions/{subscription_id}"),
    # Any signed-in user authors (AD8, tasks.md D.4); every strategy read goes
    # through the author's own repository, and the pair catalogue through the
    # user's own pools.
    ("POST", "/api/strategies"),
    ("GET", "/api/strategies"),
    ("GET", "/api/strategies/{strategy_id}"),
    ("PATCH", "/api/strategies/{strategy_id}"),
    ("DELETE", "/api/strategies/{strategy_id}"),
    ("GET", "/api/strategies/{strategy_id}/events"),
    ("GET", "/api/strategies/{strategy_id}/share-preview"),
    ("PUT", "/api/strategies/{strategy_id}/allowed-pairs"),
    ("POST", "/api/strategies/{strategy_id}/archive"),
    ("POST", "/api/strategies/{strategy_id}/webhook-secret"),
    ("POST", "/api/strategies/{strategy_id}/invite-codes"),
    ("GET", "/api/strategies/{strategy_id}/invite-codes"),
    ("DELETE", "/api/strategies/{strategy_id}/invite-codes/{code_id}"),
    ("GET", "/api/pools/{exchange}/{venue}/{settlement_currency}/available-pairs"),
    # The one read that crosses users on purpose (tasks.md F.4). They answer no
    # user's rows: only what a public strategy shows to everyone signed in.
    ("GET", "/api/public/strategies"),
    ("GET", "/api/public/strategies/{strategy_id}"),
    ("GET", "/api/public/strategies/{strategy_id}/record"),
    # A code names its strategy to whoever holds it (tasks.md K.6), counted as on the page.
    ("POST", "/api/public/invite-codes/lookup"),
    # Any author needs the origin to build their webhook's URL (tasks.md G.4). It is
    # one setting, the same for everyone, and no user's rows.
    ("GET", "/api/webhook-origin"),
}
OUTSIDE_ACCESS = {"/webhook/tradingview", "/health"}

#: Public-site LS4: until the profile is complete, what stores or trades for the
#: user answers 409 ``PROFILE_INCOMPLETE``.
GATED_UNTIL_SIGNED_UP = {
    ("PUT", "/api/credentials/{exchange}"),
    ("POST", "/api/subscriptions"),
    ("PATCH", "/api/subscriptions/{subscription_id}"),
    ("POST", "/api/strategies"),
    ("PUT", "/api/strategies/{strategy_id}/allowed-pairs"),
    ("POST", "/api/strategies/{strategy_id}/webhook-secret"),
    ("POST", "/api/strategies/{strategy_id}/invite-codes"),
    ("POST", "/api/me/mode"),
    # Paying a plan, moving up and the renewal spend or arrange the user's money (PP.5a).
    ("POST", "/api/me/billing/purchase"),
    ("POST", "/api/me/billing/move-up"),
    ("PUT", "/api/me/billing/renewal"),
    # Asking for a deposit address assigns the next index of a network (PP.5b).
    ("POST", "/api/me/billing/deposit-address"),
}
#: Gated like the set above, with one way out: a body of exactly
#: ``{"enabled": false}``. An author who has not signed up can stop their strategy
#: (and then archive it); every other change still waits for the sign-up.
GATED_BUT_FOR_DISABLING = {
    ("PATCH", "/api/strategies/{strategy_id}"),
}
#: What a user who has not signed up may still do: get out, or get in.
WAYS_OUT_AND_IN = {
    ("DELETE", "/api/credentials/{exchange}"),
    ("POST", "/api/positions/{allocation_id}/close"),
    ("POST", "/api/subscriptions/{subscription_id}/leave"),
    ("POST", "/api/strategies/{strategy_id}/archive"),
    ("DELETE", "/api/strategies/{strategy_id}"),
    ("DELETE", "/api/strategies/{strategy_id}/invite-codes/{code_id}"),
    # Answers a lookup and stores nothing of the user's.
    ("POST", "/api/public/invite-codes/lookup"),
    # A public label, stored on the user's own row; it trades nothing.
    ("PUT", "/api/me/display-name"),
    ("DELETE", "/api/me"),
    ("PUT", "/api/me/profile"),
    ("POST", "/api/me/acceptance"),
    # Correcting one's own name (Ley 25.326 art. 16) does not wait on new terms.
    ("PUT", "/api/me/profile/name"),
    # What stays active when the user's own plan lapses (PP.4): their own strategies and
    # subscriptions, and only while a grace runs, which needs a plan they already hold.
    ("PUT", "/api/me/plan/choice"),
    # Cancelling a purchase that waits for a payment spends nothing (PP.5a).
    ("DELETE", "/api/me/billing/purchase"),
}
_WRITES = {"POST", "PUT", "PATCH", "DELETE"}


def _calls(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    for dependency in dependant.dependencies:
        if dependency.call is not None:
            yield dependency.call
        yield from _calls(dependency)


def _routes() -> dict[tuple[str, str], set[Callable[..., Any]]]:
    """(method, path) -> every dependency its requests run, the router's included.

    Keyed by method too, so a second router adding an unguarded method to a path
    another router guards is not hidden behind it. FastAPI 0.141 includes routers
    lazily, so ``app.routes`` alone hides every mounted router;
    ``iter_route_contexts`` resolves them with their prefix and their router-level
    dependencies (as ``test_no_pool_management_surface.py`` does). HEAD and
    OPTIONS are dropped: Starlette adds them around a declared method."""
    routes: dict[tuple[str, str], set[Callable[..., Any]]] = {}
    for route in iter_route_contexts(create_app().routes):
        dependant = getattr(route, "dependant", None)
        if route.path is None or not isinstance(dependant, Dependant):
            continue
        for method in set(route.methods or ()) - {"HEAD", "OPTIONS"}:
            routes.setdefault((method, route.path), set()).update(_calls(dependant))
    return routes


def _admin_only() -> list[tuple[str, str]]:
    return sorted(
        (method, path)
        for method, path in _routes()
        if path.startswith("/api/")
        and path not in OPEN_TO_ANY_USER
        and (method, path) not in SCOPED_TO_THE_SIGNED_IN_USER
    )


def test_every_api_route_but_me_and_the_scoped_ones_requires_the_admin() -> None:
    routes = _routes()
    admin_only = _admin_only()

    unguarded = [key for key in admin_only if require_admin not in routes[key]]

    assert len(admin_only) >= 3  # a walk that found nothing would pass for free
    assert unguarded == []


def test_the_scoped_routes_are_exactly_the_api_routes_that_do_not_require_the_admin() -> None:
    """The explicit set and the walk agree both ways: no listed route is missing
    from the app, and no route skips ``require_admin`` without being listed."""
    routes = _routes()

    without_admin = {
        key
        for key, calls in routes.items()
        if key[1].startswith("/api/")
        and key[1] not in OPEN_TO_ANY_USER
        and require_admin not in calls
    }

    assert without_admin == SCOPED_TO_THE_SIGNED_IN_USER


def test_every_scoped_route_resolves_the_signed_in_user_and_not_the_admin() -> None:
    routes = _routes()

    for key in sorted(SCOPED_TO_THE_SIGNED_IN_USER):
        assert key in routes, key
        assert verified_email in routes[key], key
        assert current_user in routes[key], key
        assert require_admin not in routes[key], key


async def test_every_scoped_route_refuses_a_missing_or_forged_assertion_with_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Authorization loosened, authentication did not: no lifespan and no
    database run, so the 401 is the sign-in's own."""
    sign_in_as_admin(monkeypatch)
    transport = ASGITransport(app=create_app())

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for method, path in sorted(SCOPED_TO_THE_SIGNED_IN_USER):
            concrete = re.sub(r"\{[^}]+\}", str(uuid4()), path)
            for headers in ({}, FORGED_HEADERS):
                response = await client.request(method, concrete, headers=headers)

                assert response.status_code == 401, f"{method} {path}"
                assert response.json() == {"detail": UNAUTHORIZED_DETAIL}, f"{method} {path}"


async def test_every_api_route_but_me_forbids_a_signed_in_user_who_is_not_the_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The structural walk above, proven by requests: one per (method, path) of
    every router, sent by a user Access signed in who is not the admin. No
    lifespan runs, so no handler could answer: the 403 is the guard's."""
    sign_in_as_admin(monkeypatch)
    admin_only = _admin_only()
    transport = ASGITransport(app=create_app())

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for method, path in admin_only:
            concrete = re.sub(r"\{[^}]+\}", str(uuid4()), path)
            response = await client.request(method, concrete, headers=OTHER_HEADERS)

            assert response.status_code == 403, f"{method} {path}"
            assert response.json() == {"detail": FORBIDDEN_DETAIL}, f"{method} {path}"

    assert len(admin_only) >= 3


def test_every_write_a_user_reaches_is_either_gated_or_a_way_out_or_in() -> None:
    routes = _routes()
    user_writes = {
        key
        for key, calls in routes.items()
        if key[0] in _WRITES and key[1].startswith("/api/") and require_admin not in calls
    }

    assert GATED_UNTIL_SIGNED_UP.isdisjoint(WAYS_OUT_AND_IN)
    assert GATED_BUT_FOR_DISABLING.isdisjoint(GATED_UNTIL_SIGNED_UP | WAYS_OUT_AND_IN)
    assert user_writes == GATED_UNTIL_SIGNED_UP | GATED_BUT_FOR_DISABLING | WAYS_OUT_AND_IN


def test_the_gated_routes_require_a_complete_profile_and_the_others_do_not() -> None:
    routes = _routes()

    for key in sorted(GATED_UNTIL_SIGNED_UP):
        assert require_complete_profile in routes[key], key
    for key in sorted(WAYS_OUT_AND_IN):
        assert require_complete_profile not in routes[key], key


def test_the_routes_gated_but_for_disabling_run_that_gate_and_not_the_whole_one() -> None:
    """Their gate reads the body before it decides, so it is a dependency of its own;
    what it lets through is pinned in ``test_me_profile_router``."""
    routes = _routes()

    for key in sorted(GATED_BUT_FOR_DISABLING):
        names = {call.__name__ for call in routes[key]}
        assert "require_complete_profile_unless_disabling" in names, key
        assert require_complete_profile not in routes[key], key


def test_me_requires_a_signed_in_user_and_not_the_admin() -> None:
    calls = _routes()[("GET", "/api/me")]

    assert verified_email in calls
    assert require_admin not in calls


def test_the_webhook_and_health_ask_nobody_to_sign_in() -> None:
    routes = _routes()
    outside = {key: calls for key, calls in routes.items() if key[1] in OUTSIDE_ACCESS}

    assert {path for _, path in outside} == OUTSIDE_ACCESS
    for calls in outside.values():
        assert verified_email not in calls
        assert require_admin not in calls
