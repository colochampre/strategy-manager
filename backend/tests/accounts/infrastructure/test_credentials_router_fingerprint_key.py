"""``PUT /api/credentials/{exchange}`` and the credential fingerprint secret
(account-uniqueness AU.2, D5).

Without a usable ``CREDENTIAL_FINGERPRINT_KEY`` no key is saved: the save answers
503 and logs one ERROR, as an unusable master key does, instead of saving a key
nothing compares. The wiring is built from a ``Settings`` made here with
``_env_file=None`` (``save_credential_for``), so no test changes the process's own.

Every key and secret is made up.
"""

import base64
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.accounts.infrastructure.credentials_router import (
    fingerprinter_or_503,
    get_save_credential,
    save_credential_for,
)
from strategy_manager.main import create_app
from strategy_manager.shared.config import Settings
from strategy_manager.shared.infrastructure.crypto import MASTER_KEY_BYTES
from tests.accounts.fakes import BYBIT_KEY, BYBIT_SECRET
from tests.identity_auth import (
    ADMIN_HEADERS,
    sign_in_as_admin,
    waive_profile_gate,
    without_a_database,
)

LOGGER = "strategy_manager.accounts.infrastructure.credentials_router"
NOT_BASE64 = "this is not base64!!!"


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in_as_admin(monkeypatch)
    waive_profile_gate(monkeypatch)


def _b64(size: int = MASTER_KEY_BYTES) -> str:
    return base64.b64encode(os.urandom(size)).decode()


def _settings(**values: str) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@asynccontextmanager
async def _serving(settings: Settings) -> AsyncIterator[AsyncClient]:
    """The route over the REAL wiring, built from ``settings``. No session is
    opened: an unusable secret refuses before one is used."""
    app = without_a_database(create_app())

    def wiring() -> Any:
        return save_credential_for(None, settings)  # type: ignore[arg-type]

    app.dependency_overrides[get_save_credential] = wiring
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        yield api


async def _put(api: AsyncClient) -> Any:
    return await api.put(
        "/api/credentials/bybit",
        json={"api_key": BYBIT_KEY, "api_secret": BYBIT_SECRET},
        headers=ADMIN_HEADERS,
    )


@pytest.mark.parametrize("secret", ["", NOT_BASE64, _b64(16), _b64(33)])
async def test_an_unusable_fingerprint_secret_answers_503_and_logs_one_error(
    secret: str, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(master_encryption_key=_b64(), credential_fingerprint_key=secret)

    async with _serving(settings) as api:
        with caplog.at_level("DEBUG"):
            response = await _put(api)

    assert response.status_code == 503
    assert response.json() == {"detail": "credential storage is not configured"}
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert len(errors) == 1
    assert "CREDENTIAL_FINGERPRINT_KEY" in errors[0].getMessage()
    for leaked in (BYBIT_KEY, BYBIT_SECRET, secret):
        if leaked:
            assert leaked not in response.text + caplog.text


async def test_a_usable_secret_builds_a_use_case_that_compares_keys() -> None:
    settings = _settings(master_encryption_key=_b64(), credential_fingerprint_key=_b64())

    use_case = save_credential_for(None, settings)  # type: ignore[arg-type]

    assert use_case._fingerprinter is not None


def test_the_master_key_is_still_checked_first(caplog: pytest.LogCaptureFixture) -> None:
    settings = _settings(master_encryption_key="", credential_fingerprint_key="")

    with caplog.at_level("DEBUG"), pytest.raises(HTTPException) as caught:
        save_credential_for(None, settings)  # type: ignore[arg-type]

    assert caught.value.status_code == 503
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert len(errors) == 1
    assert "MASTER_ENCRYPTION_KEY" in errors[0].getMessage()


def test_the_helper_hands_back_a_fingerprinter_for_a_usable_secret() -> None:
    assert fingerprinter_or_503(_b64()).fingerprint("SOME-FAKE-KEY-abcd")


def test_the_session_is_not_needed_to_refuse() -> None:
    """A refusal never touches the session, so a deployment fault does not
    open a transaction."""
    session: AsyncSession | None = None
    with pytest.raises(HTTPException):
        save_credential_for(session, _settings())  # type: ignore[arg-type]
