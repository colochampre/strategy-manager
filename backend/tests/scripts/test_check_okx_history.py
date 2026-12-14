"""The OKX history probe (okx D12 and D13), against scripted answers: no real credential (rule 1).

The probe settles, from real answers, what the reconciliation readers and the price sources
assume and nobody has seen: that ``fills-history`` filters on the fill's ``ts`` and pages
older by ``billId``, and that the public catalogue, mark price and mark-price candle read as
parsed. What these tests pin: each check says PASS or FAIL on its own line; a window that
does not filter, or a page that does not move older, fails the run; no fill at all is
UNSETTLED, never a pass; one check that raises does not hide the others; and no fill id is
ever printed whole.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from check_okx_history import run_history_probe

from strategy_manager.shared.infrastructure.okx.errors import OkxApiError
from strategy_manager.shared.infrastructure.okx.trade_client import OkxFill

NOW_MS = 1_765_500_000_000
TRADE_ID = "1234567890abcdefTRADE"
ORDER_ID = "9876543210ORDERID"


def _fill(ts: int, bill: str) -> OkxFill:
    return OkxFill(
        trade_id=TRADE_ID,
        order_id=ORDER_ID,
        side="buy",
        price=Decimal("56.21"),
        contracts=Decimal("0.01"),
        fee=Decimal("-0.00028105"),
        fee_currency="USDT",
        sub_type="1",
        timestamp_ms=ts,
        bill_id=bill,
    )


OLD = _fill(NOW_MS - 3_600_000, "BILLOLDEST0000000001")
NEW = _fill(NOW_MS - 60_000, "BILLNEWEST0000000002")


class Venue:
    """Answers as OKX should; each knob breaks one of the assumptions under test."""

    def __init__(
        self,
        fills: Sequence[OkxFill] = (OLD, NEW),
        *,
        listing: tuple[str, ...] = ("BTCUSDT", "SOLUSDT"),
        begin_filters: bool = True,
        end_filters: bool = True,
        pages_older: bool = True,
        candle: Callable[[datetime], Decimal] | None = None,
    ) -> None:
        self.held = sorted(fills, key=lambda fill: fill.timestamp_ms, reverse=True)
        self.listing = listing
        self.begin_filters = begin_filters
        self.end_filters = end_filters
        self.pages_older = pages_older
        self.candle_answer = candle
        self.windows: list[tuple[int, int]] = []
        self.minutes: list[datetime] = []

    async def catalogue(self) -> tuple[str, ...]:
        return self.listing

    async def mark(self) -> Decimal:
        return Decimal("56.30")

    async def candle(self, minute: datetime) -> Decimal:
        self.minutes.append(minute)
        if self.candle_answer is not None:
            return self.candle_answer(minute)
        return Decimal("56.28")

    async def fills(self, begin_ms: int, end_ms: int) -> list[OkxFill]:
        self.windows.append((begin_ms, end_ms))
        return [
            fill
            for fill in self.held
            if (not self.begin_filters or fill.timestamp_ms >= begin_ms)
            and (not self.end_filters or fill.timestamp_ms <= end_ms)
        ]

    async def page(self, after: str) -> list[dict[str, Any]]:
        rows = [{"billId": fill.bill_id, "ts": str(fill.timestamp_ms)} for fill in self.held]
        if not after or not self.pages_older:
            return rows[:1]
        index = [row["billId"] for row in rows].index(after)
        return rows[index + 1 : index + 2]


async def _run(venue: Venue) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = await run_history_probe(
        catalogue=venue.catalogue,
        mark=venue.mark,
        candle=venue.candle,
        fills=venue.fills,
        page=venue.page,
        market="SOLUSDT",
        now_ms=NOW_MS,
        say=lines.append,
    )
    return code, lines


def _verdict(lines: list[str], check: str) -> str:
    found = [
        line for line in lines if line.startswith(("PASS", "FAIL", "UNSETTLED")) and check in line
    ]
    assert len(found) == 1, f"one verdict line for {check!r}, got {found}"
    return found[0].split()[0]


async def test_a_venue_that_answers_as_assumed_passes_every_check() -> None:
    code, lines = await _run(Venue())

    assert code == 0
    for check in ("catalogue", "mark price", "candle", "begin filter", "end filter", "paging"):
        assert _verdict(lines, check) == "PASS"
    assert "ALL CHECKS PASSED" in lines[-1]


async def test_the_window_edges_are_reported_as_inclusive_when_okx_keeps_the_edge_fill() -> None:
    _, lines = await _run(Venue())

    assert any("begin is inclusive" in line for line in lines)
    assert any("end is inclusive" in line for line in lines)


async def test_the_whole_window_reaches_ninety_days_back() -> None:
    venue = Venue()

    await _run(venue)

    assert venue.windows[0] == (NOW_MS - 90 * 86_400_000, NOW_MS)


async def test_the_candle_asked_is_a_whole_minute_five_minutes_back() -> None:
    venue = Venue()

    await _run(venue)

    assert venue.minutes == [datetime.fromtimestamp((NOW_MS // 60_000 - 5) * 60, tz=UTC)]


async def test_a_listing_without_the_market_fails_the_catalogue() -> None:
    code, lines = await _run(Venue(listing=("BTCUSDT",)))

    assert code == 1
    assert _verdict(lines, "catalogue") == "FAIL"


async def test_a_begin_that_does_not_filter_fails() -> None:
    code, lines = await _run(Venue(begin_filters=False))

    assert code == 1
    assert _verdict(lines, "begin filter") == "FAIL"
    assert _verdict(lines, "end filter") == "PASS"


async def test_an_end_that_does_not_filter_fails() -> None:
    code, lines = await _run(Venue(end_filters=False))

    assert code == 1
    assert _verdict(lines, "end filter") == "FAIL"
    assert _verdict(lines, "begin filter") == "PASS"


async def test_a_page_that_does_not_move_older_fails_paging() -> None:
    code, lines = await _run(Venue(pages_older=False))

    assert code == 1
    assert _verdict(lines, "paging") == "FAIL"


async def test_no_fill_at_all_is_unsettled_never_a_pass() -> None:
    code, lines = await _run(Venue(fills=()))

    assert code == 2
    for check in ("begin filter", "end filter", "paging"):
        assert _verdict(lines, check) == "UNSETTLED"
    assert _verdict(lines, "catalogue") == "PASS"


async def test_one_fill_settles_the_filters_but_not_paging() -> None:
    code, lines = await _run(Venue(fills=(OLD,)))

    assert code == 2
    assert _verdict(lines, "begin filter") == "PASS"
    assert _verdict(lines, "paging") == "UNSETTLED"


async def test_a_check_that_raises_fails_alone_and_the_rest_still_run() -> None:
    def refuse(minute: datetime) -> Decimal:
        raise OkxApiError("51000 Parameter after error", code="51000", http_status=400)

    code, lines = await _run(Venue(candle=refuse))

    assert code == 1
    assert _verdict(lines, "candle") == "FAIL"
    assert any("OkxApiError" in line and "51000" in line for line in lines)
    assert _verdict(lines, "paging") == "PASS"


async def test_fills_are_listed_with_their_figures_and_no_whole_id() -> None:
    _, lines = await _run(Venue())

    text = "\n".join(lines)
    assert "56.21" in text and "0.01" in text and "-0.00028105" in text
    for secret in (TRADE_ID, ORDER_ID, OLD.bill_id, NEW.bill_id):
        assert secret not in text
    assert f"<{len(TRADE_ID)} chars>" in text
