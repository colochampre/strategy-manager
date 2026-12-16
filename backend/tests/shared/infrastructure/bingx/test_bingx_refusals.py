"""Which BingX failures decide an order and which leave its fate unknown (D8).

A definitive refusal releases the reservation; an ambiguous one keeps it and the job
retries, because the order may exist.
"""

import pytest

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal
from strategy_manager.shared.infrastructure.bingx.refusals import (
    AMBIGUOUS_CODES,
    AMBIGUOUS_STATUSES,
    AUTH_CODES,
    DUPLICATE_CLIENT_ID_CODE,
    ORDER_NOT_FOUND_CODE,
    is_definitive_refusal,
)


def test_the_codes_the_probes_named_are_pinned() -> None:
    assert ORDER_NOT_FOUND_CODE == "109421"
    assert DUPLICATE_CLIENT_ID_CODE == "101400"
    assert AUTH_CODES == {"100001", "100004", "100413", "100419"}
    assert {"100500", "109500"} <= AMBIGUOUS_CODES
    assert AMBIGUOUS_STATUSES == {408, 429}


def test_a_rule_refusal_decided_before_anything_was_sent_is_definitive() -> None:
    assert is_definitive_refusal(BingxRuleRefusal("status 25")) is True


@pytest.mark.parametrize("code", ["100001", "100004", "100413", "100419", "101400", "109400"])
def test_an_authentication_a_reused_id_and_a_business_code_are_definitive(code: str) -> None:
    assert is_definitive_refusal(BingxApiError(f"{code} no", code=code)) is True


@pytest.mark.parametrize("code", ["100500", "109500"])
def test_a_busy_or_internal_error_code_is_ambiguous(code: str) -> None:
    assert is_definitive_refusal(BingxApiError(f"{code} busy", code=code)) is False


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503])
def test_a_timeout_a_throttle_and_a_server_error_are_ambiguous(status: int) -> None:
    assert is_definitive_refusal(BingxApiError("x", http_status=status)) is False


def test_a_server_status_wins_over_a_code_that_looks_like_a_refusal() -> None:
    error = BingxApiError("101400 mismatch", code="101400", http_status=502)

    assert is_definitive_refusal(error) is False


def test_no_answer_at_all_is_ambiguous() -> None:
    assert is_definitive_refusal(BingxApiError("POST /x failed: ReadTimeout")) is False


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_a_client_error_status_without_a_code_is_definitive(status: int) -> None:
    assert is_definitive_refusal(BingxApiError("x", http_status=status)) is True
