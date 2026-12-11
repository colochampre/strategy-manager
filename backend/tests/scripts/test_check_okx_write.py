"""The OKX write probe (okx OKX.4), against a scripted OKX: no real credential (rule 1).

The probe sets the leverage and restores it, places resting stops far from the price and cancels
them, and asks for client order ids that do not exist. What these tests pin is what keeps that
safe on a real account: nothing is written without ``--confirm``, an account in the wrong mode or
holding anything on the instrument is refused before any write, the leverage is put back and every
stop is cancelled even when a step fails, and nothing printed carries an id, an IP or a key.
"""

import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

import pytest
from check_okx_write import (
    Answer,
    account_refusal,
    client_order_id,
    probe_leverage,
    run_probe,
    sanitize,
    stop_trigger,
)

INST = "SOL-USDT-SWAP"
OK = "0"


def _ok(*rows: Mapping[str, Any]) -> Answer:
    return Answer(status=200, code=OK, msg="", data=[dict(row) for row in rows])


def _refused(code: str, msg: str, *rows: Mapping[str, Any]) -> Answer:
    return Answer(status=200, code=code, msg=msg, data=[dict(row) for row in rows])


class ScriptedOkx:
    """An OKX whose answers are scripted per path; records every call in order."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.lever = "5"
        self.positions: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self.config: dict[str, Any] = {
            "acctLv": "2",
            "posMode": "net_mode",
            "perm": "read_only,trade",
            "uid": "123456789012345678",
        }
        self.stop_answer: Callable[[Mapping[str, Any]], Answer] = self._accept_stop
        self.cancel_algo_answer: Callable[[list[Mapping[str, Any]]], Answer] = self._cancel_algo
        # A (method, path) that raises, as a transport failure would, once `fail_after` calls
        # to it have gone through.
        self.fail_on: tuple[str, str] | None = None
        self.fail_after = 0
        # A path whose GET OKX refuses (a rate limit), always or only once something was written.
        self.refuse_get: str | None = None
        self.refuse_get_after_writes: str | None = None

    def _fails(self, method: str, path: str) -> bool:
        if self.fail_on != (method, path):
            return False
        done = sum(1 for m, p, _ in self.calls[:-1] if (m, p) == (method, path))
        return done >= self.fail_after

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Answer:
        self.calls.append(("GET", path, dict(params or {})))
        if self._fails("GET", path):
            raise RuntimeError(f"scripted failure on {path}")
        if path in (self.refuse_get, self.refuse_get_after_writes if self.posts() else None):
            return _refused("50011", "Too Many Requests")
        routes: dict[str, Callable[[], Answer]] = {
            "/api/v5/account/config": lambda: _ok(self.config),
            "/api/v5/public/instruments": lambda: _ok(
                {
                    "instId": INST,
                    "minSz": "0.01",
                    "lotSz": "0.01",
                    "tickSz": "0.01",
                    "ctVal": "1",
                    "state": "live",
                }
            ),
            "/api/v5/public/mark-price": lambda: _ok({"instId": INST, "markPx": "200.00"}),
            "/api/v5/account/positions": lambda: _ok(*self.positions),
            "/api/v5/trade/orders-algo-pending": lambda: _ok(*self.pending),
            "/api/v5/account/leverage-info": lambda: _ok(
                {"instId": INST, "mgnMode": "isolated", "posSide": "net", "lever": self.lever}
            ),
            "/api/v5/trade/order": lambda: _refused("51603", "Order does not exist"),
            "/api/v5/trade/order-algo": lambda: self._algo_lookup(params or {}),
        }
        return routes[path]()

    async def post(self, path: str, payload: Any) -> Answer:
        self.calls.append(("POST", path, payload))
        if self._fails("POST", path):
            raise RuntimeError(f"scripted failure on {path}")
        if path == "/api/v5/account/set-leverage":
            self.lever = payload["lever"]
            return _ok(
                {"instId": INST, "lever": payload["lever"], "mgnMode": "isolated", "posSide": "net"}
            )
        if path == "/api/v5/trade/cancel-order":
            return _refused(
                "1", "All operations failed", {"sCode": "51400", "sMsg": "Cancellation failed"}
            )
        if path == "/api/v5/trade/order-algo":
            return self.stop_answer(payload)
        if path == "/api/v5/trade/cancel-algos":
            return self.cancel_algo_answer(payload)
        raise AssertionError(f"unexpected POST {path}")

    def _accept_stop(self, payload: Mapping[str, Any]) -> Answer:
        self.pending.append(
            {"algoId": "998877665544332211", "algoClOrdId": payload["algoClOrdId"], "instId": INST}
        )
        return _ok(
            {
                "algoId": "998877665544332211",
                "algoClOrdId": payload["algoClOrdId"],
                "sCode": "0",
                "sMsg": "",
            }
        )

    def _cancel_algo(self, payload: list[Mapping[str, Any]]) -> Answer:
        wanted = {row.get("algoClOrdId") for row in payload}
        if not any(row["algoClOrdId"] in wanted for row in self.pending):
            return _refused(
                "1", "All operations failed", {"sCode": "51603", "sMsg": "Order does not exist"}
            )
        self.pending = [row for row in self.pending if row["algoClOrdId"] not in wanted]
        return _ok({"algoId": "998877665544332211", "sCode": "0", "sMsg": ""})

    def _algo_lookup(self, params: Mapping[str, str]) -> Answer:
        for row in self.pending:
            if row["algoClOrdId"] == params.get("algoClOrdId"):
                return _ok({**row, "state": "live"})
        return _refused("51603", "Order does not exist")

    def posts(self) -> list[tuple[str, Any]]:
        return [(path, payload) for method, path, payload in self.calls if method == "POST"]


async def _run(
    okx: ScriptedOkx, *, confirm: bool, leverage: int | None = None, distance: str = "0.30"
) -> tuple[int, str]:
    lines: list[str] = []
    code = await run_probe(
        okx,
        inst=INST,
        confirm=confirm,
        leverage=leverage,
        distance=Decimal(distance),
        say=lines.append,
    )
    return code, "\n".join(lines)


# -- the pure parts -------------------------------------------------------------------------


def test_a_client_order_id_is_32_alphanumerics_the_most_okx_accepts() -> None:
    ids = {client_order_id() for _ in range(50)}

    assert len(ids) == 50
    assert all(re.fullmatch(r"[0-9a-f]{32}", value) for value in ids)


def test_the_stop_trigger_sits_the_distance_below_the_mark_floored_to_the_tick() -> None:
    assert stop_trigger(Decimal("200.00"), Decimal("0.30"), Decimal("0.01")) == Decimal("140.00")
    assert stop_trigger(Decimal("0.21337"), Decimal("0.30"), Decimal("0.0001")) == Decimal("0.1493")


def test_the_probe_leverage_differs_from_the_held_one_so_the_change_can_be_seen() -> None:
    assert probe_leverage(5, None) == 2
    assert probe_leverage(2, None) == 3
    assert probe_leverage(5, 7) == 7
    with pytest.raises(ValueError, match="already holds"):
        probe_leverage(5, 5)
    with pytest.raises(ValueError, match="1 to 20"):
        probe_leverage(5, 21)


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ({"acctLv": "1", "posMode": "net_mode"}, "account mode 1"),
        ({"acctLv": "2", "posMode": "long_short_mode"}, "position mode long_short_mode"),
        ({"acctLv": "3", "posMode": "net_mode"}, "account mode 3"),
    ],
)
def test_an_account_in_another_mode_is_refused(config: dict[str, str], reason: str) -> None:
    assert reason in (account_refusal(config) or "")
    assert account_refusal({"acctLv": "2", "posMode": "net_mode"}) is None


def test_nothing_printed_carries_an_id_a_key_or_an_ip() -> None:
    payload = {
        "code": "50110",
        "msg": "Your IP 203.0.113.9 is not in the whitelist of key"
        " 1b2c3d4e-0000-1111-2222-333344445555",
        "data": [
            {
                "instId": INST,
                "algoId": "998877665544332211",
                "algoClOrdId": "ab" * 16,
                "uid": "123",
                "ordId": "42",
                "ordIdList": ["5566778899", "1234"],
                "sMsg": "from 2001:db8::1",
            }
        ],
    }

    shown = sanitize(payload)

    row = shown["data"][0]
    assert row["instId"] == INST
    assert [row["algoId"], row["algoClOrdId"], row["uid"], row["ordId"]] == [
        "<18 chars>",
        "<32 chars>",
        "<3 chars>",
        "<2 chars>",
    ]
    # A fired algo order names the orders it placed in a list.
    assert row["ordIdList"] == ["<10 chars>", "<4 chars>"]
    text = repr(shown)
    for leaked in ("203.0.113.9", "1b2c3d4e-0000", "2001:db8", "998877665544332211", "5566778899"):
        assert leaked not in text


# -- the run ------------------------------------------------------------------------------------


async def test_a_preview_reads_everything_and_writes_nothing() -> None:
    okx = ScriptedOkx()

    code, out = await _run(okx, confirm=False)

    assert code == 0
    assert okx.posts() == []
    looked_up = [params for method, path, params in okx.calls if path == "/api/v5/trade/order"]
    # The unknown id is asked for twice: as 32 hex characters, and as a UUID with its dashes (36).
    assert [len(params["clOrdId"]) for params in looked_up] == [32, 36]
    assert "nothing was written" in out


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(
            lambda okx: okx.positions.append({"instId": INST, "pos": "1"}), id="an open position"
        ),
        pytest.param(
            lambda okx: okx.pending.append({"algoId": "1", "algoClOrdId": "x", "instId": INST}),
            id="a resting algo order",
        ),
        pytest.param(
            lambda okx: okx.config.update(posMode="long_short_mode"), id="a hedged account"
        ),
    ],
)
async def test_an_account_holding_anything_or_in_another_mode_is_refused_before_any_write(
    setup: Callable[[ScriptedOkx], object],
) -> None:
    okx = ScriptedOkx()
    setup(okx)

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert okx.posts() == []
    assert "nothing was written" in out


async def test_a_leverage_or_distance_out_of_bounds_is_refused_before_any_call() -> None:
    for kwargs in ({"leverage": 25}, {"distance": "0.05"}, {"distance": "0.60"}):
        okx = ScriptedOkx()

        code, _ = await _run(okx, confirm=True, **kwargs)  # type: ignore[arg-type]

        assert code == 1
        assert okx.calls == []


async def test_a_confirmed_run_places_and_cancels_both_stops_and_restores_the_leverage() -> (
    None
):
    okx = ScriptedOkx()

    code, out = await _run(okx, confirm=True)

    assert code == 0
    posts = okx.posts()
    levers = [payload["lever"] for path, payload in posts if path == "/api/v5/account/set-leverage"]
    assert levers == ["2", "5"]
    assert okx.lever == "5"
    stops = [payload for path, payload in posts if path == "/api/v5/trade/order-algo"]
    # One sized stop and one that closes the whole position; both reduce-only sells far below
    # the mark, triggered on the mark price.
    assert [("sz" in stop, stop.get("closeFraction")) for stop in stops] == [
        (True, None),
        (False, "1"),
    ]
    for stop in stops:
        assert {
            k: stop[k]
            for k in (
                "instId",
                "tdMode",
                "side",
                "ordType",
                "slOrdPx",
                "slTriggerPxType",
                "slTriggerPx",
            )
        } == {
            "instId": INST,
            "tdMode": "isolated",
            "side": "sell",
            "ordType": "conditional",
            "slOrdPx": "-1",
            "slTriggerPxType": "mark",
            "slTriggerPx": "140.00",
        }
        assert stop.get("reduceOnly") is True or stop.get("closeFraction") == "1"
    cancelled = [
        payload[0]["algoClOrdId"] for path, payload in posts if path == "/api/v5/trade/cancel-algos"
    ]
    # The unknown id's cancel first, then each placed stop's, by its own client id.
    assert cancelled[1:] == [stop["algoClOrdId"] for stop in stops]
    assert okx.pending == []
    assert "998877665544332211" not in out
    assert "PROBE DONE" in out


async def test_a_stop_okx_refuses_is_recorded_and_the_run_goes_on() -> None:
    okx = ScriptedOkx()
    okx.stop_answer = lambda payload: _refused(
        "1", "All operations failed", {"sCode": "51169", "sMsg": "no position"}
    )

    code, out = await _run(okx, confirm=True)

    assert code == 0
    assert "51169" in out
    cancels = [payload for path, payload in okx.posts() if path == "/api/v5/trade/cancel-algos"]
    assert len(cancels) == 1  # only the unknown id's: nothing was placed, so nothing is cancelled
    assert okx.lever == "5"


async def test_a_stop_that_cannot_be_cancelled_fails_the_run_and_still_restores_the_leverage() -> (
    None
):
    okx = ScriptedOkx()
    okx.cancel_algo_answer = lambda payload: _refused(
        "1", "All operations failed", {"sCode": "51000", "sMsg": "busy"}
    )

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert okx.lever == "5"
    assert "CANCEL BY HAND" in out
    assert "PROBE DONE" not in out


async def test_a_failure_while_a_stop_rests_still_says_to_cancel_it_by_hand() -> None:
    okx = ScriptedOkx()
    accept_cancel = okx.cancel_algo_answer

    def cancel(payload: list[Mapping[str, Any]]) -> Answer:
        if any(row["algoClOrdId"] == payload[0]["algoClOrdId"] for row in okx.pending):
            raise RuntimeError("scripted failure on the stop's cancel")
        return accept_cancel(payload)

    okx.cancel_algo_answer = cancel
    lines: list[str] = []

    with pytest.raises(RuntimeError, match="scripted failure"):
        await run_probe(
            okx, inst=INST, confirm=True, leverage=None, distance=Decimal("0.30"), say=lines.append
        )

    out = "\n".join(lines)
    assert "CANCEL BY HAND" in out
    assert "1 conditional order(s) still rest" in out
    assert okx.lever == "5"


async def test_a_failure_after_the_leverage_changed_still_restores_it() -> None:
    okx = ScriptedOkx()
    okx.fail_on = ("POST", "/api/v5/trade/order-algo")

    with pytest.raises(RuntimeError, match="scripted failure"):
        await _run(okx, confirm=True)

    levers = [
        payload["lever"] for path, payload in okx.posts() if path == "/api/v5/account/set-leverage"
    ]
    assert levers == ["2", "5"]
    assert okx.lever == "5"


@pytest.mark.parametrize(
    "path", ["/api/v5/account/positions", "/api/v5/trade/orders-algo-pending"]
)
async def test_an_unreadable_position_or_order_list_is_refused_not_read_as_empty(
    path: str,
) -> None:
    """A refused read answers no rows; taking that for "nothing is open" would set the
    leverage under a real position."""
    okx = ScriptedOkx()
    okx.refuse_get = path

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert okx.posts() == []
    assert "could not be read" in out


@pytest.mark.parametrize(
    "path", ["/api/v5/account/positions", "/api/v5/trade/orders-algo-pending"]
)
async def test_an_unreadable_final_check_fails_the_run(path: str) -> None:
    okx = ScriptedOkx()
    okx.refuse_get_after_writes = path

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert "could not be read" in out
    assert "CANCEL BY HAND" in out
    assert "PROBE DONE" not in out


async def test_a_restore_that_raises_still_runs_the_final_checks_and_says_so() -> None:
    okx = ScriptedOkx()
    okx.fail_on, okx.fail_after = ("POST", "/api/v5/account/set-leverage"), 1

    code, out = await _run(okx, confirm=True)

    assert code == 1
    assert okx.lever == "2"
    assert "restoring the leverage raised RuntimeError" in out
    final_reads = [path for method, path, _ in okx.calls[-2:]]
    assert final_reads == ["/api/v5/trade/orders-algo-pending", "/api/v5/account/positions"]
    assert "CANCEL BY HAND" in out
