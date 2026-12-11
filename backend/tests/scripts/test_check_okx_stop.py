"""The OKX fired-stop probe (okx OKX.6b), against a scripted OKX: no real credential (rule 1).

The probe opens the smallest long with its stop attached just under the mark, waits for ordinary
volatility to fire it, and records how a fired stop reads: the algo order once triggered, the
order it placed, and that order's fills. What these tests pin: nothing is sent without
``--confirm``; the stop sits where asked; a stop that fires is read through the order it names and
never closed over; one that does not fire in time is closed at market, and the run says so; and
the shared cleanup still runs.
"""

from decimal import Decimal
from typing import Any

import pytest
from check_okx_stop import run_stop_probe
from check_okx_write import Answer

from tests.scripts.test_check_okx_round_trip import INST, ORDER, ScriptedOkx, _ok, _refused

HISTORY = "/api/v5/trade/orders-algo-history"


class FiringOkx(ScriptedOkx):
    """Fires the resting stop once the position has been read ``fire_after`` times."""

    def __init__(self, *, fire_after: int | None = 3) -> None:
        super().__init__()
        self.fire_after = fire_after
        self.position_reads = 0
        self.history: list[dict[str, Any]] = []
        self.name_no_order = False

    async def get(self, path: str, params: Any = None) -> Answer:
        if path == "/api/v5/account/positions" and self.pos != 0:
            self.position_reads += 1
            if self.fire_after is not None and self.position_reads > self.fire_after:
                self._fire()
        if path == HISTORY:
            self.calls.append(("GET", path, dict(params or {})))
            rows = [row for row in self.history if row["algoId"] == (params or {}).get("algoId")]
            return _ok(*rows)
        return await super().get(path, params)

    def _fire(self) -> None:
        (stop,) = self.pending
        self.pending = []
        order_id = "7100000000000000001"
        size = self.pos
        self.pos = Decimal("0")
        price = Decimal("56.91")
        self.fills.append(
            {
                "ordId": order_id,
                "tradeId": "3",
                "billId": "4",
                "side": "sell",
                "fillPx": str(price),
                "fillSz": str(size),
                "fee": str(-(size * price * Decimal("0.0005"))),
                "feeCcy": "USDT",
                "subType": "2",
            }
        )
        self.history.append(
            {
                **stop,
                "state": "effective",
                "actualSz": str(size),
                "actualPx": str(price),
                "ordIdList": [] if self.name_no_order else [order_id],
            }
        )


async def _no_wait(_: float) -> None:
    return None


async def _run(
    okx: ScriptedOkx, *, confirm: bool, distance: str = "0.0015", wait_minutes: int = 15
) -> tuple[int, str]:
    lines: list[str] = []
    code = await run_stop_probe(
        okx,
        inst=INST,
        confirm=confirm,
        contracts=None,
        distance=Decimal(distance),
        wait_minutes=wait_minutes,
        say=lines.append,
        sleep=_no_wait,
    )
    return code, "\n".join(lines)


def _orders(okx: ScriptedOkx) -> list[Any]:
    return [payload for path, payload in okx.posts() if path == ORDER]


async def test_a_preview_reads_and_sends_nothing() -> None:
    okx = FiringOkx()

    code, out = await _run(okx, confirm=False)

    assert code == 0
    assert okx.posts() == []
    assert "wait up to 15 minutes" in out
    assert "nothing was sent" in out


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"distance": "0.0001"}, "--distance"),
        ({"distance": "0.03"}, "--distance"),
        ({"wait_minutes": 0}, "--wait-minutes"),
        ({"wait_minutes": 61}, "--wait-minutes"),
    ],
)
async def test_a_stop_or_wait_out_of_bounds_is_refused_before_any_call(
    kwargs: dict[str, Any], reason: str
) -> None:
    okx = FiringOkx()

    code, out = await _run(okx, confirm=True, **kwargs)

    assert code == 1
    assert okx.calls == []
    assert reason in out


async def test_a_fired_stop_is_read_through_the_order_it_names_and_nothing_closes_over_it() -> None:
    okx = FiringOkx()

    code, out = await _run(okx, confirm=True)

    assert code == 0
    (opening,) = _orders(okx)  # the stop closed the position; no close was sent
    (stop,) = opening["attachAlgoOrds"]
    # 0.15% under the 57.00 mark, floored to the 0.01 tick.
    assert stop["slTriggerPx"] == "56.91"
    assert stop["slTriggerPxType"] == "mark"
    history_reads = [params for method, path, params in okx.calls if path == HISTORY]
    assert history_reads == [{"ordType": "conditional", "algoId": "887000000000000000000"}]
    stop_fill_reads = [
        params["ordId"]
        for method, path, params in okx.calls
        if path == "/api/v5/trade/fills" and params.get("ordId") == "7100000000000000001"
    ]
    assert stop_fill_reads == ["7100000000000000001"]
    assert "the stop fired" in out
    # Fees 0.000285 + 0.00028455, and 0.09 lower on 0.01 SOL.
    assert "cost 0.00146955 USDT" in out
    assert "7100000000000000001" not in out
    assert "STOP PROBE DONE" in out


async def test_a_stop_that_does_not_fire_in_time_is_closed_at_market_and_said() -> None:
    okx = FiringOkx(fire_after=None)

    code, out = await _run(okx, confirm=True, wait_minutes=1)

    assert code == 2
    assert [order.get("reduceOnly") for order in _orders(okx)] == [None, True]
    assert okx.pos == 0
    assert okx.pending == []
    assert "STOP DID NOT FIRE" in out
    assert "STOP PROBE DONE" not in out


async def test_a_fired_stop_naming_no_order_fails_the_run_without_a_cost() -> None:
    okx = FiringOkx()
    okx.name_no_order = True

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert "named no order" in out
    assert "cost" not in out


async def test_a_refused_opening_sends_nothing_else() -> None:
    okx = FiringOkx()
    okx.refuse_opening = "51008"

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert len(_orders(okx)) == 1
    assert "the opening was refused" in out


async def test_a_position_read_refused_while_waiting_still_ends_in_the_cleanup() -> None:
    okx = FiringOkx(fire_after=None)
    real_get = okx.get

    async def get(path: str, params: Any = None) -> Answer:
        if path == "/api/v5/account/positions" and okx.position_reads == 2:
            okx.position_reads += 1
            return _refused("50011", "Too Many Requests")
        return await real_get(path, params)

    okx.get = get  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="could not be read"):
        await _run(okx, confirm=True)

    assert okx.pos == 0
    assert okx.pending == []
