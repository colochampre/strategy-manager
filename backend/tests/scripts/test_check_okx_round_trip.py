"""The OKX round trip (okx OKX.6), against a scripted OKX: no real credential (rule 1).

The probe opens the smallest long on a perpetual with its stop attached, reads what the
execution adapter will need, closes it and reports the cost. What these tests pin is what keeps
that safe with real money: nothing is sent without ``--confirm``, nothing opens on an account in
the wrong mode, holding anything on the instrument, or above the size and stop limits, and
whatever goes wrong after the opening, the position is closed and every stop left is cancelled.
"""

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

import pytest
from check_okx_round_trip import Fill, round_trip_cost, run_round_trip, stop_refusal
from check_okx_write import Answer

INST = "SOL-USDT-SWAP"
ORDER = "/api/v5/trade/order"


def _ok(*rows: Mapping[str, Any]) -> Answer:
    return Answer(status=200, code="0", msg="", data=[dict(row) for row in rows])


def _refused(code: str, msg: str, *rows: Mapping[str, Any]) -> Answer:
    return Answer(status=200, code=code, msg=msg, data=[dict(row) for row in rows])


class ScriptedOkx:
    """An OKX that fills market orders at the mark and keeps one net position."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.mark = Decimal("57.00")
        self.lever = "3"
        self.pos = Decimal("0")
        self.pending: list[dict[str, Any]] = []
        self.fills: list[dict[str, Any]] = []
        self.orders: dict[str, dict[str, Any]] = {}
        self.config: dict[str, Any] = {
            "acctLv": "2",
            "posMode": "net_mode",
            "perm": "read_only,trade",
        }
        # OKX keeps the attached stop resting after the position closes, or removes it.
        self.stop_survives_close = False
        self.refuse_opening: str | None = None
        self.refuse_closes = 0
        self.hide_fills = False
        self.fail_on: tuple[str, str] | None = None

    def posts(self) -> list[tuple[str, Any]]:
        return [(path, payload) for method, path, payload in self.calls if method == "POST"]

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Answer:
        params = dict(params or {})
        self.calls.append(("GET", path, params))
        if self.fail_on == ("GET", path):
            raise RuntimeError(f"scripted failure on {path}")
        if path == "/api/v5/account/config":
            return _ok(self.config)
        if path == "/api/v5/public/instruments":
            return _ok(
                {
                    "instId": INST,
                    "minSz": "0.01",
                    "lotSz": "0.01",
                    "tickSz": "0.01",
                    "ctVal": "1",
                    "state": "live",
                }
            )
        if path == "/api/v5/public/mark-price":
            return _ok({"instId": INST, "markPx": str(self.mark)})
        if path == "/api/v5/account/positions":
            rows = (
                []
                if self.pos == 0
                else [{"instId": INST, "pos": str(self.pos), "mgnMode": "isolated"}]
            )
            return _ok(*rows)
        if path == "/api/v5/trade/orders-algo-pending":
            return _ok(*[row for row in self.pending if row["ordType"] == params.get("ordType")])
        if path == "/api/v5/account/leverage-info":
            return _ok(
                {"instId": INST, "mgnMode": "isolated", "posSide": "net", "lever": self.lever}
            )
        if path == "/api/v5/account/balance":
            return _ok({"details": [{"ccy": "USDT", "availBal": "5.66", "availEq": "5.66"}]})
        if path == "/api/v5/account/trade-fee":
            return _ok({"takerU": "-0.0005", "makerU": "-0.0002"})
        if path == ORDER:
            order = self.orders.get(params.get("clOrdId", ""))
            return _ok(order) if order else _refused("51603", "Order does not exist")
        if path == "/api/v5/trade/fills":
            if self.hide_fills:
                return _ok()
            return _ok(*[fill for fill in self.fills if fill["ordId"] == params.get("ordId")])
        if path == "/api/v5/trade/order-algo":
            rows = [row for row in self.pending if row["algoClOrdId"] == params.get("algoClOrdId")]
            return _ok(*rows) if rows else _refused("51603", "Order does not exist")
        raise AssertionError(f"unexpected GET {path}")

    async def post(self, path: str, payload: Any) -> Answer:
        self.calls.append(("POST", path, payload))
        if self.fail_on == ("POST", path):
            raise RuntimeError(f"scripted failure on {path}")
        if path == ORDER:
            return self._order(payload)
        if path == "/api/v5/trade/cancel-algos":
            ids = {row["algoId"] for row in payload}
            self.pending = [row for row in self.pending if row["algoId"] not in ids]
            return _ok(*[{"algoId": algo_id, "sCode": "0", "sMsg": ""} for algo_id in ids])
        raise AssertionError(f"unexpected POST {path}")

    def _order(self, payload: Mapping[str, Any]) -> Answer:
        closing = payload.get("reduceOnly") is True
        if closing and self.refuse_closes:
            self.refuse_closes -= 1
            return _refused(
                "1",
                "All operations failed",
                {"sCode": "50001", "sMsg": "Service temporarily unavailable"},
            )
        if not closing and self.refuse_opening:
            return _refused(
                "1", "All operations failed", {"sCode": self.refuse_opening, "sMsg": "refused"}
            )
        size = Decimal(payload["sz"])
        order_id = str(7000000000000000000 + len(self.orders))
        self.pos += -size if payload["side"] == "sell" else size
        fee = -(size * self.mark * Decimal("0.0005"))
        self.fills.append(
            {
                "ordId": order_id,
                "tradeId": "1",
                "billId": "2",
                "side": payload["side"],
                "fillPx": str(self.mark),
                "fillSz": str(size),
                "fee": str(fee),
                "feeCcy": "USDT",
            }
        )
        self.orders[payload["clOrdId"]] = {
            "ordId": order_id,
            "clOrdId": payload["clOrdId"],
            "state": "filled",
            "avgPx": str(self.mark),
            "accFillSz": str(size),
        }
        for attached in payload.get("attachAlgoOrds", []):
            self.pending.append(
                {
                    "algoId": "88" + order_id,
                    "algoClOrdId": attached["attachAlgoClOrdId"],
                    "ordType": "conditional",
                    "instId": INST,
                }
            )
        if closing and self.pos == 0 and not self.stop_survives_close:
            self.pending = []
        return _ok({"ordId": order_id, "clOrdId": payload["clOrdId"], "sCode": "0", "sMsg": ""})


async def _no_wait(_: float) -> None:
    return None


async def _run(
    okx: ScriptedOkx, *, confirm: bool, contracts: str | None = None, distance: str = "0.10"
) -> tuple[int, str]:
    lines: list[str] = []
    code = await run_round_trip(
        okx,
        inst=INST,
        confirm=confirm,
        contracts=Decimal(contracts) if contracts else None,
        distance=Decimal(distance),
        say=lines.append,
        sleep=_no_wait,
    )
    return code, "\n".join(lines)


def _orders(okx: ScriptedOkx) -> list[Any]:
    return [payload for path, payload in okx.posts() if path == ORDER]


# -- the pure parts -------------------------------------------------------------------------


def test_the_cost_is_both_fees_plus_the_price_move_in_contract_units() -> None:
    fills = [
        Fill(
            side="buy",
            price=Decimal("57.00"),
            size=Decimal("0.02"),
            fee=Decimal("-0.00057"),
            fee_ccy="USDT",
        ),
        Fill(
            side="sell",
            price=Decimal("56.90"),
            size=Decimal("0.02"),
            fee=Decimal("-0.000569"),
            fee_ccy="USDT",
        ),
    ]

    fees, move, cost = round_trip_cost(fills, ct_val=Decimal("10"))

    assert fees == Decimal("-0.001139")
    # 0.02 contracts of 10 SOL each, 0.10 lower on the way out.
    assert move == Decimal("-0.0200")
    assert cost == Decimal("0.021139")


def test_a_stop_beyond_what_the_leverage_allows_is_refused() -> None:
    # The stop comes before liquidation: leverage * (stop% + 1) must not pass 100.
    assert stop_refusal(3, Decimal("0.30")) is None
    assert "at 3x" in (stop_refusal(3, Decimal("0.40")) or "")
    assert stop_refusal(20, Decimal("0.04")) is None
    assert stop_refusal(20, Decimal("0.05")) is not None


# -- the run ------------------------------------------------------------------------------------


async def test_a_preview_reads_and_sends_nothing() -> None:
    okx = ScriptedOkx()

    code, out = await _run(okx, confirm=False)

    assert code == 0
    assert okx.posts() == []
    assert "would open 0.01 contracts" in out
    assert "nothing was sent" in out


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(lambda okx: setattr(okx, "pos", Decimal("1")), id="an open position"),
        pytest.param(
            lambda okx: okx.pending.append(
                {"algoId": "1", "algoClOrdId": "x", "ordType": "conditional", "instId": INST}
            ),
            id="a resting stop",
        ),
        pytest.param(lambda okx: okx.config.update(acctLv="1"), id="spot mode"),
    ],
)
async def test_nothing_opens_on_an_account_holding_anything_or_in_another_mode(
    setup: Callable[[ScriptedOkx], object],
) -> None:
    okx = ScriptedOkx()
    setup(okx)

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert _orders(okx) == []
    assert "nothing was sent" in out


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"contracts": "0.50"}, "notional"),
        ({"contracts": "0.015"}, "lot"),
        ({"distance": "0.40"}, "--distance"),
        # Within the bounds, but past liquidation at the 5x the instrument holds.
        ({"distance": "0.30", "lever": "5"}, "at 5x"),
    ],
)
async def test_a_size_or_stop_out_of_bounds_is_refused_before_anything_is_sent(
    kwargs: dict[str, str], reason: str
) -> None:
    okx = ScriptedOkx()
    okx.lever = kwargs.pop("lever", okx.lever)

    code, out = await _run(okx, confirm=True, **kwargs)  # type: ignore[arg-type]

    assert code == 1
    assert okx.posts() == []
    assert reason in out


async def test_a_round_trip_opens_with_its_stop_closes_reduce_only_and_reports_the_cost() -> (
    None
):
    okx = ScriptedOkx()

    code, out = await _run(okx, confirm=True)

    assert code == 0
    opening, closing = _orders(okx)
    assert {k: opening[k] for k in ("instId", "tdMode", "side", "ordType", "sz")} == {
        "instId": INST,
        "tdMode": "isolated",
        "side": "buy",
        "ordType": "market",
        "sz": "0.01",
    }
    assert len(opening["clOrdId"]) == 32
    (stop,) = opening["attachAlgoOrds"]
    assert {k: stop[k] for k in ("slTriggerPx", "slOrdPx", "slTriggerPxType")} == {
        "slTriggerPx": "51.30",
        "slOrdPx": "-1",
        "slTriggerPxType": "mark",
    }
    assert len(stop["attachAlgoClOrdId"]) == 32
    assert {k: closing[k] for k in ("instId", "tdMode", "side", "ordType", "sz", "reduceOnly")} == {
        "instId": INST,
        "tdMode": "isolated",
        "side": "sell",
        "ordType": "market",
        "sz": "0.01",
        "reduceOnly": True,
    }
    assert okx.pos == 0
    assert okx.pending == []
    assert "the attached stop was gone after the close" in out
    assert "cost 0.00057 USDT" in out
    assert "7000000000000000000" not in out
    assert "ROUND TRIP DONE" in out


async def test_a_stop_left_resting_after_the_close_is_cancelled_and_recorded() -> None:
    okx = ScriptedOkx()
    okx.stop_survives_close = True

    code, out = await _run(okx, confirm=True)

    assert code == 0
    assert okx.pending == []
    assert "the attached stop still rested after the close" in out
    cancels = [payload for path, payload in okx.posts() if path == "/api/v5/trade/cancel-algos"]
    assert cancels == [[{"instId": INST, "algoId": "887000000000000000000"}]]


async def test_a_refused_opening_sends_nothing_else_and_fails_the_run() -> None:
    okx = ScriptedOkx()
    okx.refuse_opening = "51008"

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert len(_orders(okx)) == 1
    assert "51008" in out
    assert "the opening was refused" in out


async def test_a_failure_after_the_opening_still_closes_the_position_and_cancels_its_stop() -> None:
    okx = ScriptedOkx()
    okx.stop_survives_close = True
    okx.fail_on = ("GET", "/api/v5/trade/fills")

    with pytest.raises(RuntimeError, match="scripted failure"):
        await _run(okx, confirm=True)

    assert okx.pos == 0
    assert okx.pending == []
    assert [order.get("reduceOnly") for order in _orders(okx)] == [None, True]


async def test_a_close_refused_twice_leaves_the_run_failed_saying_close_by_hand() -> None:
    okx = ScriptedOkx()
    okx.refuse_closes = 2

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert okx.pos == Decimal("0.01")
    # The stop is what protects the position left open: it is never cancelled under it.
    assert len(okx.pending) == 1
    assert "CLOSE BY HAND" in out
    assert "ROUND TRIP DONE" not in out


async def test_fills_that_never_arrive_fail_the_run_instead_of_reporting_a_cost() -> None:
    """With no fills read, the cost printed would be made up; the round trip is still closed."""
    okx = ScriptedOkx()
    okx.hide_fills = True

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert okx.pos == 0
    assert "no fills were read" in out
    assert "cost" not in out
    assert "ROUND TRIP DONE" not in out
