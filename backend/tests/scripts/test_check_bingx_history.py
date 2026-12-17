"""The BingX history probe (bingx BX.7), against scripted answers: no real credential (rule 1).

The probe settles, from real answers, what the reconciliation readers and the price sources
assume and nobody has seen: that ``allFillOrders`` filters on the fill's time, that the ids
built from a fill never collide, and that the public catalogue, mark price and mark-price
candle read as parsed. What these tests pin: each check says PASS or FAIL on its own line; a
window that does not filter, or two fills sharing an id, fails the run; no fill at all is
UNSETTLED, never a pass; one check that raises does not hide the others; the report-only
lines carry no verdict; and no order id or fill id is ever printed whole.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from check_bingx_history import run_history_probe

from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    MAX_FILL_WINDOW_MS,
    BingxFill,
)

NOW_MS = 1_765_500_000_000
ORDER_A = "1234567890123456789"
ORDER_B = "9876543210987654321"
HOUR_MS = 3_600_000


def _fill(ms: int, order_id: str = ORDER_A, quantity: str = "0.5") -> BingxFill:
    return BingxFill(
        order_id=order_id,
        symbol="SOL-USDT",
        side="BUY",
        price=Decimal("56.21"),
        quantity=Decimal(quantity),
        fee=Decimal("0.0140525"),
        fee_currency="USDT",
        filled_ms=ms,
    )


OLD = _fill(NOW_MS - 3 * HOUR_MS, ORDER_A)
NEW = _fill(NOW_MS - 60_000, ORDER_B)

RAW_CANDLE = [{"openTime": 1_765_499_700_000, "open": "56", "close": "56.28", "high": "57"}]


class Venue:
    """Answers as BingX should; each knob breaks one of the assumptions under test."""

    def __init__(
        self,
        fills: Sequence[BingxFill] = (OLD, NEW),
        *,
        listing: tuple[str, ...] = ("BTCUSDT", "SOLUSDT"),
        begin_filters: bool = True,
        end_filters: bool = True,
        candle: Callable[[datetime], Decimal] | None = None,
        raw: Any = RAW_CANDLE,
        raw_error: Exception | None = None,
        window_error: Exception | None = None,
        limit_rows: int | Exception = 0,
    ) -> None:
        self.held = list(fills)
        self.listing = listing
        self.begin_filters = begin_filters
        self.end_filters = end_filters
        self.candle_answer = candle
        self.raw = raw
        self.raw_error = raw_error
        self.window_error = window_error
        self.limit_rows = limit_rows
        self.windows: list[tuple[int, int]] = []
        self.minutes: list[datetime] = []
        self.raw_asked: list[int] = []
        self.limits: list[tuple[int, int]] = []

    async def catalogue(self) -> tuple[str, ...]:
        return self.listing

    async def mark(self) -> Decimal:
        return Decimal("56.30")

    async def candle(self, minute: datetime) -> Decimal:
        self.minutes.append(minute)
        if self.candle_answer is not None:
            return self.candle_answer(minute)
        return Decimal("56.28")

    async def raw_candle(self, minute_ms: int) -> Any:
        self.raw_asked.append(minute_ms)
        if self.raw_error is not None:
            raise self.raw_error
        return self.raw

    async def fills(self, start_ms: int, end_ms: int) -> list[BingxFill]:
        self.windows.append((start_ms, end_ms))
        if self.window_error is not None:
            raise self.window_error
        return [
            fill
            for fill in self.held
            if (not self.begin_filters or fill.filled_ms >= start_ms)
            and (not self.end_filters or fill.filled_ms <= end_ms)
        ]

    async def seven_day(self, start_ms: int, end_ms: int) -> int:
        self.limits.append((start_ms, end_ms))
        if isinstance(self.limit_rows, Exception):
            raise self.limit_rows
        return self.limit_rows


async def _run(venue: Venue) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = await run_history_probe(
        catalogue=venue.catalogue,
        mark=venue.mark,
        candle=venue.candle,
        raw_candle=venue.raw_candle,
        fills=venue.fills,
        seven_day=venue.seven_day,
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


CHECKS = ("catalogue", "mark price", "candle", "begin filter", "end filter", "fill ids unique")


async def test_a_venue_that_answers_as_assumed_passes_every_check() -> None:
    code, lines = await _run(Venue())

    for check in CHECKS:
        assert _verdict(lines, check) == "PASS"
    assert code == 0
    assert "ALL CHECKS PASSED" in lines[-1]


async def test_the_window_edges_are_reported_as_inclusive_when_bingx_keeps_the_edge_fill() -> None:
    _, lines = await _run(Venue())

    assert any("begin is inclusive" in line for line in lines)
    assert any("end is inclusive" in line for line in lines)


async def test_the_window_is_the_last_seven_days_less_an_hour() -> None:
    venue = Venue()

    await _run(venue)

    assert venue.windows[0] == (NOW_MS - (MAX_FILL_WINDOW_MS - HOUR_MS), NOW_MS)


async def test_the_candle_asked_is_a_whole_minute_five_minutes_back() -> None:
    venue = Venue()

    await _run(venue)

    minute = (NOW_MS // 60_000 - 5) * 60_000
    assert venue.minutes == [datetime.fromtimestamp(minute / 1000, tz=UTC)]
    assert venue.raw_asked == [minute]


async def test_the_raw_candle_shape_is_printed_as_names_and_type_names() -> None:
    _, lines = await _run(Venue())

    shape = [line for line in lines if "close" in line and "openTime" in line]
    assert len(shape) == 1
    assert "int" in shape[0] and "str" in shape[0]
    assert "high" in shape[0] and "open" in shape[0]
    assert "56.28" not in shape[0]


async def test_a_raw_candle_read_that_fails_is_printed_and_not_fatal() -> None:
    code, lines = await _run(Venue(raw_error=BingxApiError("100400 bad interval", code="100400")))

    assert code == 0
    assert any("raw candle" in line and "BingxApiError" in line for line in lines)
    assert _verdict(lines, "candle") == "PASS"


async def test_a_listing_without_the_market_fails_the_catalogue() -> None:
    code, lines = await _run(Venue(listing=("BTCUSDT",)))

    assert code == 1
    assert _verdict(lines, "catalogue") == "FAIL"


async def test_a_mark_price_that_is_not_positive_fails() -> None:
    venue = Venue()

    async def zero() -> Decimal:
        return Decimal(0)

    lines: list[str] = []
    code = await run_history_probe(
        catalogue=venue.catalogue,
        mark=zero,
        candle=venue.candle,
        raw_candle=venue.raw_candle,
        fills=venue.fills,
        seven_day=venue.seven_day,
        market="SOLUSDT",
        now_ms=NOW_MS,
        say=lines.append,
    )

    assert code == 1
    assert _verdict(lines, "mark price") == "FAIL"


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


async def test_no_fill_at_all_is_unsettled_never_a_pass() -> None:
    code, lines = await _run(Venue(fills=()))

    assert code == 2
    for check in ("begin filter", "end filter", "fill ids unique"):
        assert _verdict(lines, check) == "UNSETTLED"
    assert _verdict(lines, "catalogue") == "PASS"


async def test_two_fills_that_share_an_id_fail_the_unique_check_naming_how_many() -> None:
    twin = _fill(NOW_MS - 2 * HOUR_MS, ORDER_B)
    code, lines = await _run(Venue(fills=(OLD, twin, twin)))

    assert code == 1
    assert _verdict(lines, "fill ids unique") == "FAIL"
    detail = next(line for line in lines if line.startswith("FAIL fill ids unique"))
    assert "1" in detail


async def test_fills_of_one_order_with_different_figures_do_not_collide() -> None:
    first = _fill(NOW_MS - 2 * HOUR_MS, ORDER_A, "0.5")
    second = _fill(NOW_MS - 2 * HOUR_MS, ORDER_A, "0.7")
    _, lines = await _run(Venue(fills=(first, second)))

    assert _verdict(lines, "fill ids unique") == "PASS"
    assert any("one order produced 2 fills" in line for line in lines)


async def test_the_row_count_is_reported_against_the_unverified_cap() -> None:
    _, lines = await _run(Venue())

    assert any("2 rows; the cap is unverified, 100 or more is refused" in line for line in lines)


async def test_the_seven_day_limit_is_asked_once_beyond_the_window_and_never_a_verdict() -> None:
    venue = Venue(limit_rows=3)

    _, lines = await _run(venue)

    assert venue.limits == [(NOW_MS - MAX_FILL_WINDOW_MS - HOUR_MS, NOW_MS)]
    report = [line for line in lines if "seven-day limit" in line]
    assert len(report) == 1
    assert "answered with 3 rows" in report[0]
    assert not report[0].startswith(("PASS", "FAIL", "UNSETTLED"))


async def test_a_refused_seven_day_read_reports_its_code_and_does_not_fail_the_run() -> None:
    refusal = BingxApiError("100400 beyond seven days", code="100400")
    code, lines = await _run(Venue(limit_rows=refusal))

    assert code == 0
    assert any(
        "seven-day limit" in line and "refused" in line and "100400" in line for line in lines
    )


async def test_a_window_that_cannot_be_read_fails_every_window_check() -> None:
    code, lines = await _run(Venue(window_error=BingxApiError("101500 rate", code="101500")))

    assert code == 1
    for check in ("begin filter", "end filter", "fill ids unique"):
        assert _verdict(lines, check) == "FAIL"
    assert _verdict(lines, "catalogue") == "PASS"
    assert any("could not be read" in line and "BingxApiError" in line for line in lines)


async def test_a_check_that_raises_fails_alone_and_the_rest_still_run() -> None:
    def refuse(minute: datetime) -> Decimal:
        raise BingxApiError("100400 no candle", code="100400")

    code, lines = await _run(Venue(candle=refuse))

    assert code == 1
    assert _verdict(lines, "candle") == "FAIL"
    assert any("BingxApiError" in line and "100400" in line for line in lines)
    assert _verdict(lines, "fill ids unique") == "PASS"


async def test_fills_are_listed_with_their_figures_and_no_whole_id() -> None:
    _, lines = await _run(Venue())

    text = "\n".join(lines)
    assert "56.21" in text and "0.5" in text and "0.0140525" in text and "USDT" in text
    for secret in (ORDER_A, ORDER_B, OLD.fill_id, NEW.fill_id):
        assert secret not in text
    assert f"<{len(ORDER_A)} chars>" in text
    assert f"<{len(OLD.fill_id)} chars>" in text
