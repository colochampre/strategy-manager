"""The BingX transfer script (bingx BX.4), against a scripted BingX: no real credential (rule 1).

It moves the user's own USDT into the perpetual wallet. What these tests pin is what keeps that
safe on a real account: nothing moves without ``--confirm``, never more than the source holds or
the script's ceiling, one request and never a retry (BingX takes no client id for a transfer), a
``transferErrorMsg`` read as the failure it is, the balances read again afterwards, and nothing
printed that carries the transfer's id, a key or an IP.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest
from transfer_bingx_funds import MAX_AMOUNT, amount_refusal, run_transfer

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.read_client import (
    BingxAssetBalance,
    BingxCurrencyBalance,
)

TRAN_ID = "8374927364827"
CALLER_IP = "203.0.113.7"


class ScriptedBingx:
    """A BingX whose balances move when a transfer is acknowledged, unless told otherwise."""

    def __init__(
        self,
        *,
        fund: str = "40",
        spot: str = "12",
        perpetual: str = "0",
        answer: Any = None,
        refusal: BingxApiError | None = None,
        moves: bool = True,
        reads_fail_after_transfer: bool = False,
    ) -> None:
        self.fund = Decimal(fund)
        self.spot = Decimal(spot)
        self.perpetual = Decimal(perpetual)
        self._answer = (
            answer
            if answer is not None
            else {"tranId": TRAN_ID, "transferId": TRAN_ID, "transferErrorMsg": ""}
        )
        self._refusal = refusal
        self._moves = moves
        self._reads_fail_after_transfer = reads_fail_after_transfer
        self.transfers: list[dict[str, str]] = []

    async def fund_balances(self) -> list[BingxAssetBalance]:
        if self._reads_fail_after_transfer and self.transfers:
            raise BingxApiError("GET /openApi/fund/v1/account/balance failed: ReadTimeout")
        return [
            BingxAssetBalance(asset="BTC", free=Decimal("0.1"), locked=Decimal(0)),
            BingxAssetBalance(asset="USDT", free=self.fund, locked=Decimal(1)),
        ]

    async def spot_balances(self) -> list[BingxAssetBalance]:
        return [BingxAssetBalance(asset="USDT", free=self.spot, locked=Decimal(0))]

    async def perpetual_balances(self) -> list[BingxCurrencyBalance]:
        return [
            BingxCurrencyBalance(asset="USDT", balance=self.perpetual, available=self.perpetual),
            BingxCurrencyBalance(asset="USDC", balance=Decimal(7), available=Decimal(7)),
        ]

    async def transfer(self, params: Mapping[str, str]) -> Any:
        self.transfers.append(dict(params))
        if self._refusal is not None:
            raise self._refusal
        if (
            self._moves
            and isinstance(self._answer, dict)
            and not self._answer.get("transferErrorMsg")
        ):
            amount = Decimal(params["amount"])
            if params["fromAccount"] == "fund":
                self.fund -= amount
            else:
                self.spot -= amount
            self.perpetual += amount
        return self._answer


async def _run(venue: ScriptedBingx, **over: Any) -> int:
    args: dict[str, Any] = {"source": "fund", "amount": Decimal(5), "confirm": True}
    args.update(over)
    return await run_transfer(venue, **args)


async def test_without_confirm_it_reads_and_moves_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = ScriptedBingx()

    assert await _run(venue, confirm=False) == 0

    out = capsys.readouterr().out
    assert venue.transfers == []
    assert "fund=40 USDT" in out
    assert "spot=12 USDT" in out
    assert "perpetual=0 USDT" in out
    assert "PREVIEW ONLY" in out


@pytest.mark.parametrize(("source", "free"), [("fund", "4.99"), ("spot", "4.99")])
async def test_it_refuses_more_than_the_source_holds_before_any_transfer(
    source: str, free: str, capsys: pytest.CaptureFixture[str]
) -> None:
    venue = ScriptedBingx(fund=free if source == "fund" else "40", spot=free)

    assert await _run(venue, source=source) == 1

    assert venue.transfers == []
    assert f"{source} holds {free} USDT" in capsys.readouterr().err


@pytest.mark.parametrize("source", ["fund", "spot"])
async def test_confirm_sends_one_transfer_into_the_perpetual_wallet_and_reads_it_back(
    source: str, capsys: pytest.CaptureFixture[str]
) -> None:
    venue = ScriptedBingx()

    assert await _run(venue, source=source, amount=Decimal("5.50")) == 0

    assert venue.transfers == [
        {"fromAccount": source, "toAccount": "USDTMPerp", "asset": "USDT", "amount": "5.5"}
    ]
    captured = capsys.readouterr()
    assert "perpetual=5.5 USDT" in captured.out
    assert "moved 5.50 USDT from " + source + " into the perpetual wallet" in captured.out
    assert TRAN_ID not in captured.out + captured.err
    assert f"<{len(TRAN_ID)} chars>" in captured.out


async def test_a_transfer_error_message_under_code_zero_is_a_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = {"tranId": "", "transferErrorMsg": f"risk control for {CALLER_IP}"}
    venue = ScriptedBingx(answer=answer)

    assert await _run(venue) == 1

    captured = capsys.readouterr()
    assert len(venue.transfers) == 1
    assert "risk control" in captured.err
    assert CALLER_IP not in captured.out + captured.err
    assert "moved" not in captured.out


@pytest.mark.parametrize("status", [None, 401])
async def test_an_authentication_refusal_is_reported_once_and_never_retried(
    status: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    refusal = BingxApiError("100004 permission denied", code="100004", http_status=status)
    venue = ScriptedBingx(refusal=refusal)

    assert await _run(venue) == 1

    err = capsys.readouterr().err
    assert len(venue.transfers) == 1
    assert "REFUSED code=100004" in err
    assert "Nothing was moved" in err


async def test_balances_that_cannot_be_read_after_an_acknowledgement_are_an_unknown_outcome(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = ScriptedBingx(reads_fail_after_transfer=True)

    assert await _run(venue) == 1

    captured = capsys.readouterr()
    assert len(venue.transfers) == 1
    assert "OUTCOME UNKNOWN" in captured.err
    assert "a second run is a second transfer" in captured.err
    assert "moved" not in captured.out


@pytest.mark.parametrize(
    "refusal",
    [
        BingxApiError("POST /openApi/api/asset/v1/transfer failed: ReadTimeout"),
        BingxApiError("POST returned HTTP 502", http_status=502),
        BingxApiError("100500 System busy. Please retry later.", code="100500"),
        BingxApiError("109500 Internal server error", code="109500", http_status=500),
    ],
)
async def test_an_unknown_outcome_is_never_retried_and_says_to_read_the_balances(
    refusal: BingxApiError, capsys: pytest.CaptureFixture[str]
) -> None:
    venue = ScriptedBingx(refusal=refusal)

    assert await _run(venue) == 1

    captured = capsys.readouterr()
    assert len(venue.transfers) == 1
    assert "OUTCOME UNKNOWN" in captured.err
    assert "a second run is a second transfer" in captured.err
    assert "after" in captured.out


@pytest.mark.parametrize("answer", ["not an object", ["tranId"]])
async def test_an_acknowledgement_that_is_not_an_object_is_an_unknown_outcome(
    answer: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    venue = ScriptedBingx(answer=answer)

    assert await _run(venue) == 1

    assert "OUTCOME UNKNOWN" in capsys.readouterr().err


async def test_an_acknowledged_transfer_the_wallet_does_not_show_is_not_reported_as_moved(
    capsys: pytest.CaptureFixture[str],
) -> None:
    venue = ScriptedBingx(moves=False)

    assert await _run(venue) == 1

    captured = capsys.readouterr()
    assert "moved" not in captured.out
    assert "does not show it yet" in captured.err


@pytest.mark.parametrize("amount", ["0", "-1", str(MAX_AMOUNT + Decimal("0.01"))])
def test_an_amount_that_is_not_positive_or_over_the_ceiling_is_refused(amount: str) -> None:
    assert amount_refusal(Decimal(amount)) is not None


@pytest.mark.parametrize("amount", ["0.01", "5", str(MAX_AMOUNT)])
def test_an_amount_within_the_ceiling_is_accepted(amount: str) -> None:
    assert amount_refusal(Decimal(amount)) is None
