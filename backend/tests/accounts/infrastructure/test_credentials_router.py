"""API tests for ``PUT``, ``DELETE`` and ``GET /api/credentials`` (tasks.md 6b.2, 6b.6, 6e.7;
design 8a § C, design § 4b).

The PUT tests need no database: the router is mounted through ``create_app()``
(so the ``/api`` prefix and the admin guard are part of what is proven) with
``get_save_credential`` overridden to a REAL ``SaveCredential`` over the fake
venue and writer of ``tests/accounts/fakes.py``. The fake venue records every
request, which is what makes "nothing was sent to the venue" an assertion.

The GET tests run against real PostgreSQL with the REAL vault, and use a cipher
that refuses to decrypt: the API process never decrypts (decision 5), so any
path that tried would fail loudly here.

Every key and secret is a sentinel (rule 1), and none is ever printed by an
assertion message.
"""

import ast
import base64
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import Depends
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.accounts.application.delete_credential import DeleteCredential
from strategy_manager.accounts.application.ports import PoolExposure
from strategy_manager.accounts.application.save_credential import SaveCredential, SaveOutcome
from strategy_manager.accounts.domain.errors import (
    ConcurrentCredentialSave,
    ExchangeAccountTaken,
    KeyRejected,
    VenueUnreachable,
)
from strategy_manager.accounts.domain.exchange_credential import (
    ExchangeCredential,
    KeyFacts,
)
from strategy_manager.accounts.domain.key_policy import PermissionSnapshot
from strategy_manager.accounts.infrastructure import credentials_router
from strategy_manager.accounts.infrastructure.capital_pool_writer import (
    SqlAlchemyCapitalPoolWriter,
)
from strategy_manager.accounts.infrastructure.credential_revoker import (
    SqlAlchemyCredentialRevoker,
)
from strategy_manager.accounts.infrastructure.credential_vault import SqlAlchemyCredentialVault
from strategy_manager.accounts.infrastructure.credentials_router import (
    OUTCOME_STATUS,
    get_delete_credential,
    get_save_credential,
)
from strategy_manager.accounts.infrastructure.key_inspectors.bybit import BybitKeyInspector
from strategy_manager.accounts.infrastructure.models import ExchangeCredentialRow
from strategy_manager.accounts.infrastructure.pool_exposure_adapter import PoolExposureAdapter
from strategy_manager.execution.infrastructure.live_exposure import SqlAlchemyLiveExposure
from strategy_manager.identity.infrastructure.dependencies import UNAUTHORIZED_DETAIL
from strategy_manager.main import create_app
from strategy_manager.shared import db as shared_db
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.infrastructure.crypto import (
    MASTER_KEY_BYTES,
    Envelope,
    EnvelopeCipher,
)
from strategy_manager.strategies.infrastructure.pool_lock_adapter import PoolLockAdapter
from tests.accounts.fakes import (
    BINANCE_KEY,
    BINANCE_SECRET,
    BYBIT_KEY,
    BYBIT_SECRET,
    NOW,
    READ_ONLY_SNAPSHOT,
    TRADING_SNAPSHOT,
    TRANSFER_SNAPSHOT,
    FixedRealExposure,
    RecordingCommit,
    RecordingInspector,
    RecordingPoolLock,
    RecordingPoolWriter,
    RecordingWriter,
    TickingClock,
    any_fingerprinter,
    registry_for,
)
from tests.accounts.pool_seed import (
    clear_discrepancies,
    seed_discrepancy,
    seed_execution_attempt,
    seed_live_reservation,
    seed_open_position,
    seed_strategy,
    set_strategy_enabled,
)
from tests.identity_auth import (
    ADMIN_HEADERS,
    FORGED_HEADERS,
    OTHER_EMAIL,
    OTHER_HEADERS,
    SIGNED_IN_ID,
    hand_owner_pools_to_admin,
    seed_admin,
    sign_in_as_admin,
    waive_profile_gate,
    without_a_database,
)
from tests.ledger.infrastructure.conftest import (  # noqa: F401
    pg_engine,
    pg_session_factory,
)
from tests.owner import ensure_author_subscription, seed_other_user, seed_pool

WITHDRAWALS = "withdrawals_disabled_confirmed"
FUTURES = "futures_enabled_confirmed"

FACT_KEYS = {
    "validated_at",
    "trade_capable",
    "trade_capability_source",
    "trade_confirmed_at",
    "withdraw_check",
    "withdraw_confirmed_at",
    "internal_transfer",
}
ENTRY_KEYS = {"exchange", "status", "last4", "label", "stored_at"} | FACT_KEYS


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)
    waive_profile_gate(monkeypatch)


def _bybit_body(**over: Any) -> dict[str, Any]:
    return {"api_key": BYBIT_KEY, "api_secret": BYBIT_SECRET, **over}


def _binance_body(**over: Any) -> dict[str, Any]:
    return {"api_key": BINANCE_KEY, "api_secret": BINANCE_SECRET, **over}


def _use_case(
    inspector: RecordingInspector,
    writer: RecordingWriter,
    commit: RecordingCommit,
    pools: RecordingPoolWriter | None = None,
    real: tuple[str, ...] = (),
) -> SaveCredential:
    return SaveCredential(
        registry_for(inspector),
        writer,
        pools or RecordingPoolWriter(),
        commit,
        TickingClock(),
        RecordingPoolLock(),
        FixedRealExposure(real),
        fingerprinter=any_fingerprinter(),
    )


@dataclass
class Served:
    api: AsyncClient
    inspector: RecordingInspector
    writer: RecordingWriter
    commit: RecordingCommit
    pools: RecordingPoolWriter = field(default_factory=RecordingPoolWriter)


@asynccontextmanager
async def _serve(
    inspector: RecordingInspector | None = None,
    writer: RecordingWriter | None = None,
    real: tuple[str, ...] = (),
) -> AsyncIterator[Served]:
    inspector = inspector or RecordingInspector(TRADING_SNAPSHOT)
    writer = writer or RecordingWriter()
    commit = RecordingCommit()
    pools = RecordingPoolWriter()
    app = without_a_database(create_app())
    use_case = _use_case(inspector, writer, commit, pools, real)
    app.dependency_overrides[get_save_credential] = lambda: use_case
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        yield Served(api, inspector, writer, commit, pools)


async def _put_bybit(served: "Served", **over: Any) -> Response:
    return await served.api.put(
        "/api/credentials/bybit", json=_bybit_body(**over), headers=ADMIN_HEADERS
    )


def _assert_no_secret(text_: str) -> None:
    for sentinel in (BYBIT_KEY, BYBIT_SECRET, BINANCE_KEY, BINANCE_SECRET):
        assert sentinel not in text_


# --- PUT: the success answer ------------------------------------------------------------


async def test_put_credentials_returns_last4_and_facts_never_the_key_or_secret_or_a_raw_payload() -> (  # noqa: E501
    None
):
    async with _serve(RecordingInspector(TRANSFER_SNAPSHOT)) as served:
        response = await _put_bybit(served)

    assert response.status_code == 200
    assert response.json() == {
        "last4": BYBIT_KEY[-4:],
        "facts": {
            "validated_at": "2026-09-29T12:00:00Z",
            "trade_capable": True,
            "trade_capability_source": "VERIFIED",
            "trade_confirmed_at": None,
            "withdraw_check": "VERIFIED",
            "withdraw_confirmed_at": None,
            "internal_transfer": True,
        },
        "warnings": [],
    }
    _assert_no_secret(response.text)
    assert "permissions" not in response.text
    assert served.commit.commits == 1
    assert [credential.api_key for credential, _ in served.writer.stored] == [BYBIT_KEY]


async def test_put_credentials_enables_the_signed_in_users_pool() -> None:
    """AD8: the pool switched on is the signed-in user's, never the fixtures'
    owner nor anyone else holding a pool on the market."""
    async with _serve() as served:
        response = await _put_bybit(served)

    assert response.status_code == 200
    assert served.pools.users == [SIGNED_IN_ID]


async def test_put_a_read_only_bybit_key_is_stored_with_the_warning_and_trade_capable_false() -> (
    None
):
    async with _serve(RecordingInspector(READ_ONLY_SNAPSHOT)) as served:
        response = await _put_bybit(served)

    assert response.status_code == 200
    body = response.json()
    assert body["warnings"] == ["READ_ONLY_KEY"]
    assert body["facts"]["trade_capable"] is False
    _assert_no_secret(response.text)


async def test_put_a_binance_key_with_both_confirmations_is_stored_owner_confirmed_at_the_server_time() -> (  # noqa: E501
    None
):
    async with _serve(RecordingInspector(PermissionSnapshot())) as served:
        response = await served.api.put(
            "/api/credentials/binance",
            json=_binance_body(**{WITHDRAWALS: True, FUTURES: True}),
            headers=ADMIN_HEADERS,
        )

    assert response.status_code == 200
    facts = response.json()["facts"]
    assert facts["trade_capability_source"] == "OWNER_CONFIRMED"
    assert facts["withdraw_check"] == "OWNER_CONFIRMED"
    # One clock reading: the same instant everywhere, UTC with a Z.
    assert facts["trade_confirmed_at"] == facts["withdraw_confirmed_at"] == facts["validated_at"]
    assert facts["validated_at"] == NOW.isoformat().replace("+00:00", "Z")
    _assert_no_secret(response.text)


async def test_put_the_label_is_optional_and_a_given_one_is_stored() -> None:
    async with _serve() as served:
        default = await _put_bybit(served)
        named = await served.api.put(
            "/api/credentials/bybit", json=_bybit_body(label="trading-2"), headers=ADMIN_HEADERS
        )

    assert [default.status_code, named.status_code] == [200, 200]
    assert [credential.label for credential, _ in served.writer.stored] == ["default", "trading-2"]


# --- PUT: confirmations -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "missing"),
    [
        ({}, [WITHDRAWALS, FUTURES]),
        ({WITHDRAWALS: True}, [FUTURES]),
        ({FUTURES: True}, [WITHDRAWALS]),
        ({WITHDRAWALS: True, FUTURES: False}, [FUTURES]),
    ],
    ids=["neither", "only-withdrawals", "only-futures", "explicit-false"],
)
async def test_put_binance_missing_confirmation_422_names_the_missing_field(
    given: dict[str, bool], missing: list[str]
) -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/binance", json=_binance_body(**given), headers=ADMIN_HEADERS
        )

    assert response.status_code == 422
    body = response.json()
    assert body["outcome"] == "CONFIRMATION_REQUIRED"
    assert body["missing"] == missing
    assert set(body) == {"outcome", "detail", "missing"}
    # Before the venue: a key that cannot be stored is not worth a signed request.
    assert served.inspector.calls == []
    assert served.writer.stored == []
    assert served.commit.commits == 0
    _assert_no_secret(response.text)


@pytest.mark.parametrize("field", [WITHDRAWALS, FUTURES])
async def test_put_bybit_true_confirmation_422_not_applicable(field: str) -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/bybit", json=_bybit_body(**{field: True}), headers=ADMIN_HEADERS
        )

    assert response.status_code == 422
    body = response.json()
    assert body["outcome"] == "CONFIRMATION_NOT_APPLICABLE"
    assert field in body["detail"]
    assert "missing" not in body
    assert served.inspector.calls == []
    assert served.writer.stored == []


async def test_put_bybit_with_confirmations_false_is_fine() -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/bybit",
            json=_bybit_body(**{WITHDRAWALS: False, FUTURES: False}),
            headers=ADMIN_HEADERS,
        )

    assert response.status_code == 200


# --- PUT: the outcome-to-HTTP map -----------------------------------------------------------

_WITHDRAW_SNAPSHOT = PermissionSnapshot(wallet_permissions=frozenset({"Withdraw"}), read_only=False)
_UNAVAILABLE_SNAPSHOT = PermissionSnapshot(wallet_permissions=None, read_only=None)

#: (expected outcome, expected status, inspector, writer)
REFUSALS: list[tuple[SaveOutcome, int, RecordingInspector, RecordingWriter]] = [
    (
        SaveOutcome.KEY_REJECTED,
        422,
        RecordingInspector(error=KeyRejected("bybit rejected the key (retCode 10003)")),
        RecordingWriter(),
    ),
    (
        SaveOutcome.VENUE_UNREACHABLE,
        502,
        RecordingInspector(error=VenueUnreachable("bybit answered HTTP 503")),
        RecordingWriter(),
    ),
    (
        SaveOutcome.WITHDRAW_PERMISSION,
        422,
        RecordingInspector(_WITHDRAW_SNAPSHOT),
        RecordingWriter(),
    ),
    (
        SaveOutcome.PERMISSIONS_UNAVAILABLE,
        422,
        RecordingInspector(_UNAVAILABLE_SNAPSHOT),
        RecordingWriter(),
    ),
    (
        SaveOutcome.CONCURRENT_SAVE,
        409,
        RecordingInspector(TRADING_SNAPSHOT),
        RecordingWriter(error=ConcurrentCredentialSave("another save was stored first")),
    ),
    (
        SaveOutcome.EXCHANGE_ACCOUNT_TAKEN,
        409,
        RecordingInspector(TRADING_SNAPSHOT),
        RecordingWriter(error=ExchangeAccountTaken("another user already holds this account")),
    ),
]


@pytest.mark.parametrize(
    ("outcome", "status", "inspector", "writer"),
    REFUSALS,
    ids=[refusal[0].value for refusal in REFUSALS],
)
async def test_put_each_refusal_maps_to_its_status_with_one_body_shape(
    outcome: SaveOutcome, status: int, inspector: RecordingInspector, writer: RecordingWriter
) -> None:
    async with _serve(inspector, writer) as served:
        response = await _put_bybit(served)

    assert response.status_code == status
    body = response.json()
    assert set(body) == {"outcome", "detail"}
    assert body["outcome"] == outcome.value
    assert body["detail"]
    assert writer.stored == []
    assert served.commit.commits == 0
    _assert_no_secret(response.text)


async def test_put_a_key_that_cannot_trade_over_something_real_is_a_409_naming_the_symbol() -> None:
    writer = RecordingWriter()
    async with _serve(
        RecordingInspector(READ_ONLY_SNAPSHOT), writer, real=("STXUSDT",)
    ) as served:
        response = await _put_bybit(served)

    assert response.status_code == 409
    body = response.json()
    assert set(body) == {"outcome", "detail"}
    assert body["outcome"] == "EXCHANGE_HOLDS_REAL_EXPOSURE"
    assert "STXUSDT" in body["detail"]
    assert writer.stored == []
    assert served.commit.commits == 0
    _assert_no_secret(response.text)


def test_the_outcome_map_covers_every_save_outcome_and_only_saved_is_a_success() -> None:
    assert set(OUTCOME_STATUS) == set(SaveOutcome) - {SaveOutcome.SAVED}
    assert OUTCOME_STATUS[SaveOutcome.VENUE_UNREACHABLE] == 502
    assert OUTCOME_STATUS[SaveOutcome.CONCURRENT_SAVE] == 409
    assert {
        status for outcome, status in OUTCOME_STATUS.items()
    } == {409, 422, 502}


async def test_put_an_unserved_exchange_is_404_and_nothing_is_sent_to_any_venue() -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/pionex", json=_bybit_body(), headers=ADMIN_HEADERS
        )

    assert response.status_code == 404
    assert "pionex" in response.json()["detail"]
    assert served.inspector.calls == []
    assert served.writer.stored == []
    _assert_no_secret(response.text)


async def test_put_bingx_is_inspected_stored_and_enables_its_pool() -> None:
    """BingX is served from bingx BX.3: a key and a secret, no passphrase."""
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/bingx", json=_bybit_body(), headers=ADMIN_HEADERS
        )

    assert response.status_code == 200
    assert [c.exchange for c in served.inspector.credentials] == ["bingx"]
    assert [(c.exchange, c.api_passphrase) for c, _ in served.writer.stored] == [
        ("bingx", None)
    ]
    assert (served.pools.users, served.pools.enabled) == ([SIGNED_IN_ID], ["bingx"])
    _assert_no_secret(response.text)


async def test_put_bingx_with_a_passphrase_is_422_and_nothing_is_sent() -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/bingx",
            json=_bybit_body(api_passphrase="BINGX-HAS-NONE"),
            headers=ADMIN_HEADERS,
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "a bingx key takes no passphrase"
    assert served.inspector.calls == []
    assert served.writer.stored == []


OKX_KEY = "OKX-ROUTER-KEY-mnop"
OKX_SECRET = "OKX-ROUTER-SECRET-qrst"
OKX_PASSPHRASE = "OKX-ROUTER-PASSPHRASE-uvwx"


def _okx_body(**over: Any) -> dict[str, Any]:
    return {
        "api_key": OKX_KEY,
        "api_secret": OKX_SECRET,
        "api_passphrase": OKX_PASSPHRASE,
        **over,
    }


def _assert_no_okx_secret(text_: str) -> None:
    for sentinel in (OKX_KEY, OKX_SECRET, OKX_PASSPHRASE):
        assert sentinel not in text_


async def test_put_okx_carries_the_passphrase_to_the_inspector_and_the_vault() -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/okx", json=_okx_body(), headers=ADMIN_HEADERS
        )

    assert response.status_code == 200
    assert response.json()["last4"] == OKX_KEY[-4:]
    assert [c.api_passphrase for c in served.inspector.credentials] == [OKX_PASSPHRASE]
    assert [(c.exchange, c.api_passphrase) for c, _ in served.writer.stored] == [
        ("okx", OKX_PASSPHRASE)
    ]
    assert (served.pools.users, served.pools.enabled) == ([SIGNED_IN_ID], ["okx"])
    _assert_no_okx_secret(response.text)


async def test_put_okx_without_its_passphrase_is_422_and_nothing_is_sent() -> None:
    body = _okx_body()
    del body["api_passphrase"]
    async with _serve() as served:
        response = await served.api.put("/api/credentials/okx", json=body, headers=ADMIN_HEADERS)

    assert response.status_code == 422
    assert response.json()["detail"] == "an okx key needs its passphrase"
    assert served.inspector.calls == []
    assert served.writer.stored == []
    _assert_no_okx_secret(response.text)


async def test_put_a_passphrase_for_another_exchange_is_422_and_nothing_is_sent() -> None:
    async with _serve() as served:
        response = await _put_bybit(served, api_passphrase=OKX_PASSPHRASE)

    assert response.status_code == 422
    assert response.json()["detail"] == "a bybit key takes no passphrase"
    assert served.inspector.calls == []
    assert served.writer.stored == []
    _assert_no_secret(response.text)
    _assert_no_okx_secret(response.text)


async def test_an_invalid_passphrase_is_422_without_echoing_it() -> None:
    """``Secret`` alone does not stop pydantic echoing the raw input in a 422;
    the application's redacting validation handler does (proven by removing it)."""
    bad ="OKX-PASSPHRASE-é-yz"
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/okx", json=_okx_body(api_passphrase=bad), headers=ADMIN_HEADERS
        )

    assert response.status_code == 422
    assert bad not in response.text
    assert "OKX-PASSPHRASE" not in response.text
    assert served.inspector.calls == []


# --- PUT: the body ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    ["validated_at", "trade_confirmed_at", "withdraw_confirmed_at", "trade_capable"],
)
async def test_put_a_client_cannot_supply_a_confirmation_time_or_a_fact(extra: str) -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/bybit",
            json=_bybit_body(**{extra: "2020-01-01T00:00:00Z"}),
            headers=ADMIN_HEADERS,
        )

    assert response.status_code == 422
    assert served.inspector.calls == []
    assert served.writer.stored == []


@pytest.mark.parametrize(
    "body",
    [
        {"api_key": BYBIT_KEY, "api_secret": {"nested": BYBIT_SECRET}},
        {"api_key": [BYBIT_KEY], "api_secret": BYBIT_SECRET},
        {"api_key": BYBIT_KEY},
        {"api_key": "abc", "api_secret": BYBIT_SECRET},
        {"api_key": BYBIT_KEY, "api_secret": BYBIT_SECRET, "surprise": BYBIT_SECRET},
    ],
    ids=["secret-as-object", "key-as-list", "missing-secret", "key-too-short", "extra-field"],
)
async def test_put_a_bad_body_is_a_422_that_echoes_neither_key_nor_secret(
    body: dict[str, Any],
) -> None:
    async with _serve() as served:
        response = await served.api.put("/api/credentials/bybit", json=body, headers=ADMIN_HEADERS)

    assert response.status_code == 422
    assert response.json()["detail"], "a 422 with no errors would prove nothing"
    _assert_no_secret(response.text)
    assert served.inspector.calls == []
    assert served.writer.stored == []


async def test_put_a_malformed_json_body_is_a_422_that_echoes_nothing() -> None:
    async with _serve() as served:
        response = await served.api.put(
            "/api/credentials/bybit",
            content='{"api_key": "' + BYBIT_KEY + '", "api_secret": "' + BYBIT_SECRET,
            headers={**ADMIN_HEADERS, "Content-Type": "application/json"},
        )

    assert response.status_code == 422
    _assert_no_secret(response.text)


#: Hostile values: none may reach the venue, the store, a response or a log.
_HOSTILE = {
    "non-ascii": "KéééYYYY",
    "space": "AAAA BBBB",
    "trailing-space": "AAAABBBB ",
    "tab": "AAAA\tBBBB",
    "newline": "AAAA\nBBBB",
    "too-long": "A" * 257,
}


@pytest.mark.parametrize("field", ["api_key", "api_secret"])
@pytest.mark.parametrize("value", list(_HOSTILE.values()), ids=list(_HOSTILE))
async def test_put_a_key_or_secret_outside_printable_ascii_or_over_256_is_a_422_and_never_stored(
    field: str, value: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with _serve() as served:
        with caplog.at_level("DEBUG"):
            response = await _put_bybit(served, **{field: value})

    assert response.status_code == 422
    assert response.json()["detail"], "a 422 with no errors would prove nothing"
    assert served.inspector.calls == []
    assert served.writer.stored == []
    assert served.commit.commits == 0
    assert value not in response.text
    assert value not in caplog.text
    assert repr(value) not in response.text + caplog.text


@pytest.mark.parametrize("field", ["api_key", "api_secret"])
async def test_put_exactly_256_printable_ascii_characters_is_accepted(field: str) -> None:
    value = "".join(chr(0x21 + i % 94) for i in range(256))
    async with _serve() as served:
        response = await _put_bybit(served, **{field: value})

    assert response.status_code == 200
    assert len(served.writer.stored) == 1
    assert value not in response.text


def test_the_credential_body_never_shows_the_secret_in_its_repr() -> None:
    body = credentials_router.CredentialBody(api_key=BYBIT_KEY, api_secret=BYBIT_SECRET)  # type: ignore[arg-type]
    assert BYBIT_SECRET not in repr(body)
    assert BYBIT_SECRET not in str(body)


# --- Cache-Control: no-store on every credentials response -------------------------------


def _assert_no_store(response: Response) -> None:
    assert response.headers.get("cache-control") == "no-store"


async def test_every_put_answer_carries_no_store() -> None:
    answers: dict[str, Response] = {}
    async with _serve() as served:
        answers["200"] = await _put_bybit(served)
        answers["422-validation"] = await _put_bybit(served, api_key="abc")
        answers["422-malformed"] = await served.api.put(
            "/api/credentials/bybit",
            content="{not json",
            headers={**ADMIN_HEADERS, "Content-Type": "application/json"},
        )
        answers["422-refusal"] = await _put_bybit(served, **{WITHDRAWALS: True})
        answers["401-missing"] = await served.api.put(
            "/api/credentials/bybit", json=_bybit_body()
        )
        answers["401-wrong"] = await served.api.put(
            "/api/credentials/bybit",
            json=_bybit_body(),
            headers=FORGED_HEADERS,
        )
        answers["404"] = await served.api.put(
            "/api/credentials/pionex", json=_bybit_body(), headers=ADMIN_HEADERS
        )
    for outcome, status in (
        (SaveOutcome.CONCURRENT_SAVE, 409),
        (SaveOutcome.VENUE_UNREACHABLE, 502),
    ):
        refusal = next(r for r in REFUSALS if r[0] == outcome)
        async with _serve(refusal[2], refusal[3]) as served:
            answers[str(status)] = await _put_bybit(served)

    assert {k: v.status_code for k, v in answers.items()} == {
        "200": 200,
        "422-validation": 422,
        "422-malformed": 422,
        "422-refusal": 422,
        "401-missing": 401,
        "401-wrong": 401,
        "404": 404,
        "409": 409,
        "502": 502,
    }
    without = [k for k, v in answers.items() if v.headers.get("cache-control") != "no-store"]
    assert without == []


async def test_a_get_refused_for_its_token_carries_no_store() -> None:
    async with _serve() as served:
        missing = await served.api.get("/api/credentials")
        wrong = await served.api.get(
            "/api/credentials", headers=FORGED_HEADERS
        )

    assert [missing.status_code, wrong.status_code] == [401, 401]
    _assert_no_store(missing)
    _assert_no_store(wrong)


async def test_the_503_for_an_unusable_master_key_carries_no_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "master_encryption_key", "")
    app = without_a_database(create_app())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        response = await api.put(
            "/api/credentials/bybit", json=_bybit_body(), headers=ADMIN_HEADERS
        )

    assert response.status_code == 503
    _assert_no_store(response)


async def test_no_store_is_scoped_to_the_credentials_routes() -> None:
    async with _serve() as served:
        health = await served.api.get("/health")

    assert health.status_code == 200
    assert "cache-control" not in health.headers


# --- auth ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"), [("PUT", "/api/credentials/bybit"), ("GET", "/api/credentials")]
)
async def test_the_credential_routes_refuse_a_missing_or_wrong_token(
    method: str, path: str
) -> None:
    async with _serve() as served:
        body = _bybit_body() if method == "PUT" else None
        missing = await served.api.request(method, path, json=body)
        wrong = await served.api.request(
            method, path, json=body, headers=FORGED_HEADERS
        )

    assert [missing.status_code, wrong.status_code] == [401, 401]
    assert missing.json() == wrong.json() == {"detail": UNAUTHORIZED_DETAIL}
    assert served.inspector.calls == []
    assert served.writer.stored == []


# --- the real dependency ------------------------------------------------------------------


async def test_an_unusable_master_key_answers_503_before_anything_else_and_says_why_in_the_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(get_settings(), "master_encryption_key", "")
    app = without_a_database(create_app())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        with caplog.at_level("DEBUG"):
            response = await api.put(
                "/api/credentials/bybit", json=_bybit_body(), headers=ADMIN_HEADERS
            )

    assert response.status_code == 503
    assert response.json() == {"detail": "credential storage is not configured"}
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert len(errors) == 1
    assert "MASTER_ENCRYPTION_KEY" in errors[0].getMessage()
    _assert_no_secret(response.text + caplog.text)


# --- GET: real PostgreSQL, the real vault, a cipher that will not decrypt ---------------------


class _NeverDecrypts(EnvelopeCipher):
    """The API process never decrypts (decision 5)."""

    def unseal(self, envelope: Envelope, context: str) -> dict[str, str]:
        raise AssertionError("the credentials API tried to decrypt")


def _cipher() -> EnvelopeCipher:
    return _NeverDecrypts(os.urandom(MASTER_KEY_BYTES))


@pytest.fixture
async def factory(
    pg_session_factory: async_sessionmaker[AsyncSession],  # noqa: F811
) -> async_sessionmaker[AsyncSession]:
    """The test database with no credential rows left by another test. The
    seeded pools are the signed-in admin's: a save or a delete switches the
    signed-in user's own pool (AD8)."""
    async with pg_session_factory() as session:
        await session.execute(text("TRUNCATE exchange_credentials CASCADE"))
        await session.commit()
    await clear_discrepancies(pg_session_factory)
    await hand_owner_pools_to_admin(pg_session_factory)
    return pg_session_factory


@asynccontextmanager
async def _serve_db(
    factory: async_sessionmaker[AsyncSession], inspector: RecordingInspector | None = None
) -> AsyncIterator[Served]:
    inspector = inspector or RecordingInspector(TRANSFER_SNAPSHOT)
    cipher = _cipher()
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def _use_case_over_the_real_vault(
        session: Annotated[AsyncSession, Depends(shared_db.get_session)],
    ) -> SaveCredential:
        clock = TickingClock()
        return SaveCredential(
            registry_for(inspector),
            SqlAlchemyCredentialVault(session, cipher, clock),
            SqlAlchemyCapitalPoolWriter(session),
            session,
            clock,
            PoolLockAdapter(session),
            SqlAlchemyLiveExposure(session),
            fingerprinter=any_fingerprinter(),
        )

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[get_save_credential] = _use_case_over_the_real_vault
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        yield Served(api, inspector, RecordingWriter(), RecordingCommit())


async def _set_pool_enabled(
    factory: async_sessionmaker[AsyncSession], exchange: str, enabled: bool
) -> None:
    async with factory() as session:
        await session.execute(
            text("UPDATE capital_pools SET enabled = :enabled WHERE exchange = :exchange"),
            {"enabled": enabled, "exchange": exchange},
        )
        await session.commit()


def _entry(entries: list[dict[str, Any]], exchange: str) -> dict[str, Any]:
    found = [entry for entry in entries if entry["exchange"] == exchange]
    assert len(found) == 1, f"expected exactly one {exchange} entry, got {len(found)}"
    return found[0]


@pytest.mark.integration
async def test_get_credentials_shows_source_and_confirmation_fields_never_live_requery(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with _serve_db(factory, RecordingInspector(PermissionSnapshot())) as served:
        saved = await served.api.put(
            "/api/credentials/binance",
            json=_binance_body(**{WITHDRAWALS: True, FUTURES: True}),
            headers=ADMIN_HEADERS,
        )
        assert saved.status_code == 200
        calls_after_save = list(served.inspector.calls)

        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    assert listed.status_code == 200
    _assert_no_store(saved)
    _assert_no_store(listed)
    entry = _entry(listed.json(), "binance")
    assert entry == {
        "exchange": "binance",
        "status": "STORED",
        "last4": BINANCE_KEY[-4:],
        "label": "default",
        "stored_at": entry["stored_at"],
        "validated_at": "2026-09-29T12:00:00Z",
        "trade_capable": True,
        "trade_capability_source": "OWNER_CONFIRMED",
        "trade_confirmed_at": "2026-09-29T12:00:00Z",
        "withdraw_check": "OWNER_CONFIRMED",
        "withdraw_confirmed_at": "2026-09-29T12:00:00Z",
        "internal_transfer": None,
    }
    assert entry["stored_at"].endswith("Z")
    # The listing reads the snapshot only: no second venue request, and the
    # cipher above would have raised on any decrypt.
    assert served.inspector.calls == calls_after_save == ["binance"]
    _assert_no_secret(listed.text)


@pytest.mark.integration
async def test_get_credentials_entries_have_no_permissions_key(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with _serve_db(factory) as served:
        await served.api.put("/api/credentials/bybit", json=_bybit_body(), headers=ADMIN_HEADERS)
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    entries = listed.json()
    assert {entry["exchange"] for entry in entries} >= {"bybit"}
    for entry in entries:
        assert set(entry) == ENTRY_KEYS, entry["exchange"]
        assert "permissions" not in entry
    assert "permissions" not in listed.text
    assert "ciphertext" not in listed.text.lower()


@pytest.mark.integration
async def test_get_credentials_an_exchange_with_only_an_enabled_pool_is_empty_and_all_null(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with _serve_db(factory) as served:
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    entries = listed.json()
    # The seeded pools are pionex and bybit, all enabled, and nothing is stored.
    assert sorted(entry["exchange"] for entry in entries) == ["bybit", "pionex"]
    for entry in entries:
        assert entry["status"] == "EMPTY"
        nulled = {k: v for k, v in entry.items() if k not in {"exchange", "status"}}
        assert nulled == {key: None for key in ENTRY_KEYS - {"exchange", "status"}}


@pytest.mark.integration
async def test_get_credentials_an_exchange_with_only_a_history_row_is_listed_empty(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        vault = SqlAlchemyCredentialVault(session, _cipher(), TickingClock())
        await vault.store(
            await seed_admin(session),
            ExchangeCredential(
                exchange="binance", label="default", api_key=BINANCE_KEY, api_secret=BINANCE_SECRET
            ),
            KeyFacts.unrecorded(trade_capable=True),
        )
        await session.execute(
            text("UPDATE exchange_credentials SET is_active = false WHERE exchange = 'binance'")
        )
        await session.commit()
    await _set_pool_enabled(factory, "bybit", False)
    await _set_pool_enabled(factory, "pionex", False)

    async with _serve_db(factory) as served:
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    entries = listed.json()
    # Binance has no pool at all, no active key, and one superseded row.
    assert [entry["exchange"] for entry in entries] == ["binance"]
    assert entries[0]["status"] == "EMPTY"
    assert entries[0]["last4"] is None
    assert entries[0]["label"] is None
    _assert_no_secret(listed.text)


@pytest.mark.integration
async def test_get_credentials_an_exchange_with_no_key_no_history_and_no_enabled_pool_is_absent(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _set_pool_enabled(factory, "bybit", False)

    async with _serve_db(factory) as served:
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    assert [entry["exchange"] for entry in listed.json()] == ["pionex"]


@pytest.mark.integration
async def test_get_credentials_a_rotated_exchange_is_one_entry_the_active_key(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = "FIRST-BYBIT-KEY-1111", "SECOND-BYBIT-KEY-2222"
    async with _serve_db(factory) as served:
        one = await served.api.put(
            "/api/credentials/bybit", json=_bybit_body(api_key=first), headers=ADMIN_HEADERS
        )
        two = await served.api.put(
            "/api/credentials/bybit", json=_bybit_body(api_key=second), headers=ADMIN_HEADERS
        )
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    assert [one.status_code, two.status_code] == [200, 200]
    entry = _entry(listed.json(), "bybit")
    assert entry["status"] == "STORED"
    assert entry["last4"] == second[-4:]
    assert first not in listed.text and second not in listed.text


@pytest.mark.integration
async def test_get_credentials_a_legacy_row_reads_unrecorded_with_no_validation_time(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        vault = SqlAlchemyCredentialVault(session, _cipher(), TickingClock())
        await vault.store(
            await seed_admin(session),
            ExchangeCredential(
                exchange="pionex", label="default", api_key="PIONEX-KEY-9999", api_secret="x-secret"
            ),
            KeyFacts.unrecorded(trade_capable=True),
        )
        await session.commit()

    async with _serve_db(factory) as served:
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    entry = _entry(listed.json(), "pionex")
    assert entry["status"] == "STORED"
    assert entry["last4"] == "9999"
    assert entry["trade_capable"] is True
    assert entry["trade_capability_source"] == "UNRECORDED"
    assert entry["withdraw_check"] == "UNRECORDED"
    assert entry["validated_at"] is None
    assert entry["trade_confirmed_at"] is None
    assert entry["withdraw_confirmed_at"] is None


@pytest.mark.integration
async def test_get_credentials_lists_only_the_signed_in_users_keys_and_pools_never_another_users(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """AD8: another user holds active Bybit and Binance keys and an enabled
    Binance pool. The admin, who has stored no key, sees only their own pools,
    each EMPTY: no other user's exchange, key or last four."""
    other_bybit, other_binance = "OTHER-BYBIT-KEY-7531", "OTHER-BINANCE-KEY-8642"
    async with factory() as session:
        other = await seed_other_user(session)
        await seed_pool(session, ("binance", "usdt-m", "USDT"), user_id=other, enabled=True)
        await session.commit()
    await _store(factory, "bybit", key=other_bybit, user_id=other)
    await _store(factory, "binance", key=other_binance, user_id=other)

    async with _serve_db(factory) as served:
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    assert listed.status_code == 200
    assert [(entry["exchange"], entry["status"]) for entry in listed.json()] == [
        ("bybit", "EMPTY"),
        ("pionex", "EMPTY"),
    ]
    assert other_bybit[-4:] not in listed.text
    assert other_binance[-4:] not in listed.text


# --- the router never decrypts --------------------------------------------------------------


def test_the_listing_module_cannot_reach_a_secret_column_or_the_cipher() -> None:
    """The listing selects the columns it shows. It names no ciphertext column and
    imports no cipher, so a later edit cannot start returning what it cannot see."""
    source = Path(credentials_router.__file__).with_name("credential_listing.py").read_text("utf-8")
    tree = ast.parse(source)
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom | ast.Import)
        for alias in node.names
    }
    assert "EnvelopeCipher" not in imported
    assert "ciphertext" not in source
    assert "nonce" not in source
    assert "wrapped_dek" not in source


def test_the_revoker_and_the_delete_use_case_cannot_reach_a_secret_column_or_the_cipher() -> None:
    """Deleting a key never opens it: neither the revoker nor the use case names a
    ciphertext column or imports a cipher, and the router's DELETE wiring builds
    none."""
    base = Path(credentials_router.__file__).parent
    for path in (
        base / "credential_revoker.py",
        base.parent / "application" / "delete_credential.py",
    ):
        source = path.read_text("utf-8")
        imported = {
            alias.name
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ImportFrom | ast.Import)
            for alias in node.names
        }
        assert "EnvelopeCipher" not in imported, path.name
        for column in ("ciphertext", "nonce", "wrapped_dek", "api_secret"):
            assert column not in source, (path.name, column)


# --- DELETE: real PostgreSQL, the real use case over spies on the lock and the exposure ------


class _SpyLock:
    """Records every pool lock request, then takes the real one."""

    def __init__(self, inner: PoolLockAdapter) -> None:
        self._inner = inner
        self.calls: list[tuple[str, str, str]] = []

    async def acquire(
        self, user_id: UUID, exchange: str, venue: str, settlement_currency: str
    ) -> None:
        self.calls.append((exchange, venue, settlement_currency))
        await self._inner.acquire(user_id, exchange, venue, settlement_currency)


class _SpyExposure:
    """Records every pool-wide exposure query, then runs the real one."""

    def __init__(self, inner: PoolExposureAdapter) -> None:
        self._inner = inner
        self.calls: list[tuple[str, str, str]] = []

    async def exposure(self, user_id: UUID, pool: tuple[str, str, str]) -> PoolExposure:
        self.calls.append(pool)
        return await self._inner.exposure(user_id, pool)


@dataclass
class Deleting:
    api: AsyncClient
    lock: list[_SpyLock]
    exposure: list[_SpyExposure]

    @property
    def lock_calls(self) -> list[tuple[str, str, str]]:
        return [call for spy in self.lock for call in spy.calls]

    @property
    def exposure_calls(self) -> list[tuple[str, str, str]]:
        return [call for spy in self.exposure for call in spy.calls]


@asynccontextmanager
async def _serve_delete(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[Deleting]:
    app = create_app()
    locks: list[_SpyLock] = []
    exposures: list[_SpyExposure] = []

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def _use_case(
        session: Annotated[AsyncSession, Depends(shared_db.get_session)],
    ) -> DeleteCredential:
        lock = _SpyLock(PoolLockAdapter(session))
        exposure = _SpyExposure(PoolExposureAdapter.over(session))
        locks.append(lock)
        exposures.append(exposure)
        return DeleteCredential(
            SqlAlchemyCredentialRevoker(session, TickingClock()),
            lock,
            exposure,
            SqlAlchemyCapitalPoolWriter(session),
            session,
        )

    app.dependency_overrides[shared_db.get_session] = _session
    app.dependency_overrides[get_delete_credential] = _use_case
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        yield Deleting(api, locks, exposures)


async def _store(
    factory: async_sessionmaker[AsyncSession],
    exchange: str,
    key: str = BYBIT_KEY,
    user_id: UUID | None = None,
) -> None:
    """A key stored for the signed-in admin unless another user is named."""
    async with factory() as session:
        owner = user_id or await seed_admin(session)
        await SqlAlchemyCredentialVault(session, _cipher(), TickingClock()).store(
            owner,
            ExchangeCredential(
                exchange=exchange, label="default", api_key=key, api_secret=BYBIT_SECRET
            ),
            KeyFacts.unrecorded(trade_capable=True),
        )
        await session.commit()


async def _is_active(factory: async_sessionmaker[AsyncSession], exchange: str) -> list[bool]:
    async with factory() as session:
        rows = await session.execute(
            text("SELECT is_active FROM exchange_credentials WHERE exchange = :e"),
            {"e": exchange},
        )
        return [row[0] for row in rows.all()]


@pytest.mark.integration
async def test_the_real_wiring_saves_a_bybit_key_through_the_real_inspector_and_vault(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up 8f.3: ``get_save_credential`` is NOT overridden. The real
    ``KeyInspectorRegistry.for_settings`` builds the real Bybit inspector, whose
    only substitution is the HTTP transport: it answers from a stub, so no
    request leaves the machine. The route then seals the key in the real vault."""
    monkeypatch.setattr(
        get_settings(),
        "master_encryption_key",
        base64.b64encode(os.urandom(MASTER_KEY_BYTES)).decode(),
    )
    monkeypatch.setattr(
        get_settings(),
        "credential_fingerprint_key",
        base64.b64encode(os.urandom(MASTER_KEY_BYTES)).decode(),
    )
    requests: list[tuple[str, str]] = []

    def venue(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/v5/account/wallet-balance":
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "retMsg": "OK",
                    "result": {"list": [{"accountType": "UNIFIED", "coin": []}]},
                },
            )
        if request.url.path == "/v5/user/query-api":
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "retMsg": "OK",
                    "result": {
                        "permissions": {"Wallet": ["AccountTransfer"]},
                        "readOnly": 0,
                        "userID": 900000001,
                    },
                },
            )
        return httpx.Response(404, json={"retCode": 404, "retMsg": "unexpected path"})

    real_init = BybitKeyInspector.__init__

    def stubbed_init(self: BybitKeyInspector, **kwargs: Any) -> None:
        real_init(self, **{**kwargs, "transport": httpx.MockTransport(venue)})

    monkeypatch.setattr(BybitKeyInspector, "__init__", stubbed_init)
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[shared_db.get_session] = _session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        response = await api.put(
            "/api/credentials/bybit", json=_bybit_body(), headers=ADMIN_HEADERS
        )

    assert response.status_code == 200
    assert response.json()["last4"] == BYBIT_KEY[-4:]
    assert requests == [
        ("GET", "/v5/account/wallet-balance"),
        ("GET", "/v5/user/query-api"),
    ]
    _assert_no_secret(response.text)
    assert "900000001" not in response.text
    assert await _is_active(factory, "bybit") == [True]
    # What S2 compares is stored with the key, and none of it is in the response.
    async with factory() as session:
        row = (await session.execute(select(ExchangeCredentialRow))).scalar_one()
    assert row.exchange_account_id == "900000001"
    assert row.api_key_fingerprint is not None
    assert BYBIT_KEY not in row.api_key_fingerprint
    assert row.api_key_fingerprint not in response.text


@pytest.mark.integration
async def test_delete_credentials_404_when_no_active_row(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)

    assert response.status_code == 404
    assert response.json() == {"detail": "no active credential for exchange 'bybit'"}
    _assert_no_store(response)


@pytest.mark.integration
async def test_delete_credentials_200_status_empty_matches_never_configured_shape(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _store(factory, "bybit")

    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)
        listed = await served.api.get("/api/credentials", headers=ADMIN_HEADERS)

    assert response.status_code == 200
    body = response.json()
    assert body == {"exchange": "bybit", "status": "EMPTY"} | {
        key: None for key in ENTRY_KEYS - {"exchange", "status"}
    }
    # The listing now shows the very same entry for the exchange: its history row
    # is kept, and the key is gone.
    assert _entry(listed.json(), "bybit") == body
    assert await _is_active(factory, "bybit") == [False]
    _assert_no_secret(response.text)
    _assert_no_store(response)


@pytest.mark.integration
async def test_delete_credentials_disables_the_pool_and_a_new_save_enables_it_again(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _store(factory, "bybit")
    async with _serve_delete(factory) as served:
        await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)
    async with factory() as session:
        enabled = (
            await session.execute(
                text("SELECT enabled FROM capital_pools WHERE exchange = 'bybit'")
            )
        ).scalar_one()
    assert enabled is False

    async with _serve_db(factory) as served_save:
        saved = await served_save.api.put(
            "/api/credentials/bybit", json=_bybit_body(), headers=ADMIN_HEADERS
        )

    assert saved.status_code == 200
    async with factory() as session:
        enabled = (
            await session.execute(
                text("SELECT enabled FROM capital_pools WHERE exchange = 'bybit'")
            )
        ).scalar_one()
    assert enabled is True


async def _pool_enabled(
    factory: async_sessionmaker[AsyncSession], user_id: UUID, exchange: str
) -> bool:
    async with factory() as session:
        enabled = (
            await session.execute(
                text(
                    "SELECT enabled FROM capital_pools "
                    "WHERE user_id = :user_id AND exchange = :exchange"
                ),
                {"user_id": user_id, "exchange": exchange},
            )
        ).scalar_one()
    return bool(enabled)


@pytest.mark.integration
async def test_delete_and_save_switch_only_the_signed_in_users_pool_never_another_users(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """AD8: another user holds an ENABLED Bybit pool and a DISABLED Binance
    pool on the same markets as the admin's. Deleting the admin's Bybit key
    switches off the admin's pool only; saving the admin's Binance key switches
    on the admin's pool only."""
    async with factory() as session:
        admin = await seed_admin(session)
        other = await seed_other_user(session)
        await seed_pool(session, ("bybit", "usdt-m", "USDT"), user_id=other, enabled=True)
        await seed_pool(session, ("binance", "usdt-m", "USDT"), user_id=other, enabled=False)
        await session.commit()
    await _set_pool_enabled(factory, "binance", False)
    await _store(factory, "bybit")

    async with _serve_delete(factory) as served:
        deleted = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)
    async with _serve_db(factory, RecordingInspector(PermissionSnapshot())) as served_save:
        saved = await served_save.api.put(
            "/api/credentials/binance",
            json=_binance_body(**{WITHDRAWALS: True, FUTURES: True}),
            headers=ADMIN_HEADERS,
        )

    assert (deleted.status_code, saved.status_code) == (200, 200)
    assert await _pool_enabled(factory, admin, "bybit") is False
    assert await _pool_enabled(factory, other, "bybit") is True
    assert await _pool_enabled(factory, admin, "binance") is True
    assert await _pool_enabled(factory, other, "binance") is False


async def _flags_by_user(
    factory: async_sessionmaker[AsyncSession], exchange: str
) -> set[tuple[str, bool]]:
    async with factory() as session:
        rows = await session.execute(
            text("SELECT user_id, is_active FROM exchange_credentials WHERE exchange = :e"),
            {"e": exchange},
        )
        return {(str(row[0]), bool(row[1])) for row in rows.all()}


@pytest.mark.integration
async def test_delete_credentials_switches_off_only_the_signed_in_users_key_never_another_users(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """AD8: with only another user's Bybit key stored, the admin's DELETE is a
    404 and that key stays active. Once the admin stores their own, deleting it
    switches off the admin's key alone."""
    async with factory() as session:
        admin = await seed_admin(session)
        other = await seed_other_user(session)
        await session.commit()
    await _store(factory, "bybit", key="OTHER-BYBIT-KEY-2222", user_id=other)

    async with _serve_delete(factory) as served:
        refused = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)
    await _store(factory, "bybit")
    async with _serve_delete(factory) as served:
        deleted = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)

    assert (refused.status_code, deleted.status_code) == (404, 200)
    assert await _flags_by_user(factory, "bybit") == {(str(admin), False), (str(other), True)}


@pytest.mark.integration
async def test_delete_credentials_409_names_what_blocks_and_changes_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _store(factory, "bybit")
    # The signed-in admin is the user whose key is deleted, so the positions and
    # reservations that block it are the admin's own (multi-user design AD8).
    async with factory() as session:
        admin = await seed_admin(session)
        await session.commit()
    enabled_id = uuid4()
    holder_id = uuid4()
    await seed_strategy(factory, strategy_id=enabled_id, enabled=True, author_id=admin)
    await seed_strategy(factory, strategy_id=holder_id, enabled=False, author_id=admin)
    async with factory() as session:
        await ensure_author_subscription(session, enabled_id)
        await session.commit()
    allocation = await seed_open_position(
        factory, strategy_id=holder_id, symbol="ETHUSDT", user_id=admin
    )
    reservation = await seed_live_reservation(factory, strategy_id=holder_id, user_id=admin)
    submitted = await seed_live_reservation(
        factory, strategy_id=holder_id, status="SUBMITTED", user_id=admin
    )
    attempt = uuid4()
    await seed_execution_attempt(factory, attempt_id=attempt, reservation_id=submitted)
    await seed_discrepancy(factory, symbol="STXUSDT", user_id=admin)
    # Another user's open discrepancy on the same exchange is not this user's
    # exposure (multi-user design AD8).
    async with factory() as session:
        other = await seed_other_user(session)
        await session.commit()
    await seed_discrepancy(factory, symbol="OTHERSUSDT", user_id=other)

    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)

    assert response.status_code == 409
    body = response.json()
    assert set(body) == {
        "outcome",
        "detail",
        "enabled_strategies",
        "symbols",
        "allocations",
        "live_reservations",
        "in_flight_attempts",
        "open_discrepancies",
    }
    assert body["outcome"] == "EXCHANGE_NOT_FLAT"
    assert body["enabled_strategies"] == [
        {"id": str(enabled_id), "name": f"strategy-{enabled_id}"}
    ]
    assert body["symbols"] == ["ETHUSDT"]
    assert body["allocations"] == [str(allocation)]
    assert sorted(body["live_reservations"]) == sorted([str(reservation), str(submitted)])
    assert body["in_flight_attempts"] == [str(attempt)]
    assert body["open_discrepancies"] == ["STXUSDT"]
    _assert_no_secret(response.text)
    assert BYBIT_KEY[-4:] not in response.text
    _assert_no_store(response)
    assert await _is_active(factory, "bybit") == [True]


@pytest.mark.integration
async def test_delete_credentials_409_for_an_open_discrepancy_alone_keeps_the_key(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """Owner decision 70: nothing else is exposed, yet the key stays."""
    await _store(factory, "bybit")
    async with factory() as session:
        admin = await seed_admin(session)
        await session.commit()
    await seed_discrepancy(factory, symbol="STXUSDT", status="CONFIRMED", user_id=admin)

    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)

    assert response.status_code == 409
    body = response.json()
    assert body["outcome"] == "EXCHANGE_NOT_FLAT"
    assert body["open_discrepancies"] == ["STXUSDT"]
    assert body["enabled_strategies"] == body["symbols"] == body["allocations"] == []
    assert await _is_active(factory, "bybit") == [True]


@pytest.mark.integration
async def test_delete_credentials_for_an_exchange_without_a_known_pool_is_404_and_touches_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """Owner decision 31. An ACTIVE Pionex key, and a DELETE for it: 404 with
    FastAPI's detail, the key still active, and neither the pool lock nor the
    exposure query ever asked for."""
    await _store(factory, "pionex", key="PIONEX-FAKE-KEY-mnop")

    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/pionex", headers=ADMIN_HEADERS)

    assert response.status_code == 404
    assert response.json() == {"detail": "exchange 'pionex' is not served by this panel"}
    assert await _is_active(factory, "pionex") == [True]
    assert served.lock_calls == []
    assert served.exposure_calls == []
    _assert_no_store(response)


@pytest.mark.integration
async def test_delete_credentials_for_an_exchange_without_a_known_pool_is_404_with_no_row_too(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/kraken", headers=ADMIN_HEADERS)

    assert response.status_code == 404
    assert response.json() == {"detail": "exchange 'kraken' is not served by this panel"}
    assert served.lock_calls == []
    assert served.exposure_calls == []
    _assert_no_store(response)


@pytest.mark.integration
async def test_delete_credentials_takes_the_known_pool_lock_and_reads_its_exposure(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _store(factory, "bybit")

    async with _serve_delete(factory) as served:
        response = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)

    assert response.status_code == 200
    assert served.lock_calls == [("bybit", "usdt-m", "USDT")]
    assert served.exposure_calls == [("bybit", "usdt-m", "USDT")]


@pytest.mark.integration
async def test_delete_credentials_unauthenticated_is_401_before_anything_else(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _store(factory, "pionex", key="PIONEX-FAKE-KEY-mnop")
    await _store(factory, "bybit")

    async with _serve_delete(factory) as served:
        answers = [
            await served.api.delete(path, headers=headers)
            for path in ("/api/credentials/pionex", "/api/credentials/bybit")
            for headers in ({}, FORGED_HEADERS)
        ]

    assert [a.status_code for a in answers] == [401, 401, 401, 401]
    assert all(a.json() == {"detail": UNAUTHORIZED_DETAIL} for a in answers)
    assert served.lock_calls == []
    assert served.exposure_calls == []
    assert await _is_active(factory, "pionex") == [True]
    assert await _is_active(factory, "bybit") == [True]
    for answer in answers:
        _assert_no_store(answer)


@pytest.mark.integration
async def test_every_delete_answer_carries_no_store(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    answers: dict[str, Response] = {}
    await _store(factory, "pionex", key="PIONEX-FAKE-KEY-mnop")
    async with _serve_delete(factory) as served:
        answers["404-no-row"] = await served.api.delete(
            "/api/credentials/bybit", headers=ADMIN_HEADERS
        )
        answers["404-not-served"] = await served.api.delete(
            "/api/credentials/pionex", headers=ADMIN_HEADERS
        )
        answers["401-missing"] = await served.api.delete("/api/credentials/bybit")
        answers["401-wrong"] = await served.api.delete(
            "/api/credentials/bybit", headers=FORGED_HEADERS
        )
        await _store(factory, "bybit")
        async with factory() as session:
            admin = await seed_admin(session)
        strategy_id = uuid4()
        await seed_strategy(factory, strategy_id=strategy_id, enabled=True, author_id=admin)
        async with factory() as session:
            await ensure_author_subscription(session, strategy_id)
            await session.commit()
        answers["409"] = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)
        await set_strategy_enabled(factory, strategy_id, False)
        answers["200"] = await served.api.delete("/api/credentials/bybit", headers=ADMIN_HEADERS)

    assert {k: v.status_code for k, v in answers.items()} == {
        "404-no-row": 404,
        "404-not-served": 404,
        "401-missing": 401,
        "401-wrong": 401,
        "409": 409,
        "200": 200,
    }
    without = [k for k, v in answers.items() if v.headers.get("cache-control") != "no-store"]
    assert without == []


@pytest.mark.integration
async def test_the_delete_route_is_behind_the_admin_guard_like_the_others(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with _serve_delete(factory) as served:
        missing = await served.api.request("DELETE", "/api/credentials/bybit")
        wrong = await served.api.request(
            "DELETE", "/api/credentials/bybit", headers=FORGED_HEADERS
        )

    assert [missing.status_code, wrong.status_code] == [401, 401]
    assert missing.json() == wrong.json() == {"detail": UNAUTHORIZED_DETAIL}


# --- cross-user: a signed-in non-admin against the admin's resources (B.6) -------------------
#
# The admin is user A and holds a key and an enabled pool. User B is the e-mail
# ``OTHER_HEADERS`` signs in, who is NOT the admin: ``current_user`` resolves and
# creates their own row, so these tests reach the scoped code through the real
# sign-in instead of an overridden dependency.


async def _a_store_with_an_enabled_pool(
    factory: async_sessionmaker[AsyncSession], key: str
) -> UUID:
    async with factory() as session:
        admin = await seed_admin(session)
        await session.commit()
    await _store(factory, "bybit", key=key)
    await _set_pool_enabled(factory, "bybit", True)
    return admin


@pytest.mark.integration
async def test_cross_user_b_lists_none_of_a_keys_or_pools(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    admin_key = "ADMIN-BYBIT-KEY-QZXW"
    await _a_store_with_an_enabled_pool(factory, admin_key)

    async with _serve_db(factory) as served:
        listed = await served.api.get("/api/credentials", headers=OTHER_HEADERS)

    assert listed.status_code == 200
    assert listed.json() == []
    assert admin_key[-4:] not in listed.text


@pytest.mark.integration
async def test_cross_user_b_delete_of_a_key_is_404_and_a_key_and_pool_stay_active(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    admin = await _a_store_with_an_enabled_pool(factory, "ADMIN-BYBIT-KEY-QZXW")

    async with _serve_delete(factory) as served:
        refused = await served.api.delete("/api/credentials/bybit", headers=OTHER_HEADERS)

    assert refused.status_code == 404
    assert await _is_active(factory, "bybit") == [True]
    assert await _flags_by_user(factory, "bybit") == {(str(admin), True)}
    assert await _pool_enabled(factory, admin, "bybit") is True


@pytest.mark.integration
async def test_cross_user_b_delete_of_their_own_key_is_neither_blocked_by_nor_told_of_a_strategies(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """A's enabled strategy on the market works in A's pool with A's key, never
    B's, so it does not stand in B's way, and its id and name never reach B."""
    admin = await _a_store_with_an_enabled_pool(factory, "ADMIN-BYBIT-KEY-QZXW")
    strategy_id = uuid4()
    await seed_strategy(factory, strategy_id=strategy_id, enabled=True, author_id=admin)
    async with _serve_db(factory) as served:
        await served.api.get("/api/credentials", headers=OTHER_HEADERS)
    async with factory() as session:
        other = (
            await session.execute(
                text("SELECT id FROM users WHERE email = :e"), {"e": OTHER_EMAIL}
            )
        ).scalar_one()
    await _store(factory, "bybit", key="OTHER-BYBIT-KEY-9999", user_id=other)

    async with _serve_delete(factory) as served:
        deleted = await served.api.delete("/api/credentials/bybit", headers=OTHER_HEADERS)

    assert deleted.status_code == 200, deleted.text
    assert str(strategy_id) not in deleted.text
    assert await _flags_by_user(factory, "bybit") == {(str(admin), True), (str(other), False)}


@pytest.mark.integration
async def test_cross_user_b_save_on_a_market_leaves_a_key_and_pool_as_they_were(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """B stores their OWN key on the exchange A already has one on: it is B's,
    and A's stays active, with its pool enabled."""
    admin = await _a_store_with_an_enabled_pool(factory, "ADMIN-BYBIT-KEY-QZXW")

    async with _serve_db(factory) as served:
        saved = await served.api.put(
            "/api/credentials/bybit", json=_bybit_body(), headers=OTHER_HEADERS
        )

    assert saved.status_code == 200
    async with factory() as session:
        other = (
            await session.execute(
                text("SELECT id FROM users WHERE email = :email"), {"email": OTHER_EMAIL}
            )
        ).scalar_one()
        admin_last4 = (
            await session.execute(
                text(
                    "SELECT api_key_last4 FROM exchange_credentials "
                    "WHERE user_id = :user_id AND is_active"
                ),
                {"user_id": admin},
            )
        ).scalars().all()
    assert admin_last4 == ["QZXW"]
    assert await _flags_by_user(factory, "bybit") == {(str(admin), True), (str(other), True)}
    assert await _pool_enabled(factory, admin, "bybit") is True
