import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OverviewPage } from "@/features/overview/OverviewPage";
import { PoolPanel } from "@/features/overview/PoolPanel";
import type { OpenPool, OpenPosition } from "@/shared/api/positions";
import i18n from "@/shared/i18n";
import {
  emptyPerformance,
  lock,
  openPosition,
  openState,
  pool,
  renderAt,
  resetExchangeScope,
  setViewport,
  stubApi,
  unlock,
} from "@/test/harness";
import type { OpenPositionsStub, PerformanceStub } from "@/test/harness";

/**
 * T13, the placement half (design addendum § H, the Overview part; § K rows 24 and 26): the list is drawn
 * outside the `report !== null` condition of `PoolPanel`, after the month grid and its summary.
 */

const HEALTH = { kind: "ok", body: { status: "ok", dry_run: true } } as const;
const USDT_POOL: OpenPool = { exchange: "bybit", venue: "usdt-m", settlement_currency: "USDT" };
const BTC_POOL: OpenPool = { exchange: "bybit", venue: "inverse", settlement_currency: "BTC" };
const KEY = "bybit/usdt-m/USDT";
const BALANCE = { total: "5000.00", available: "1284.52", observed_at: "2026-09-30T10:00:00+00:00", stale: false };

beforeEach(async () => {
  unlock();
  resetExchangeScope();
  setViewport("wide");
  await act(() => i18n.changeLanguage("en"));
});
afterEach(async () => {
  vi.unstubAllGlobals();
  lock();
  await act(() => i18n.changeLanguage("en"));
});

async function settle() {
  for (let turn = 0; turn < 3; turn += 1) await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
}

function held(pair: string, where: OpenPool = USDT_POOL, overrides: Partial<OpenPosition> = {}): OpenPosition {
  return openPosition({ pool: where, currency: where.settlement_currency, markets: [pair], strategy_name: `Strategy of ${pair}`, ...overrides });
}

const answering = (positions: OpenPosition[]): OpenPositionsStub => ({ kind: "ok", body: openState(positions) });

/** A report with one closed month, so that the grid and its summary are drawn. */
function report(overrides: Record<string, unknown> = {}): PerformanceStub {
  return {
    kind: "ok",
    body: { ...emptyPerformance("bybit", "usdt-m", "USDT"), monthly: [{ year: 2026, month: 9, return: "0.0302000000" }], ...overrides },
  };
}

const NO_REPORT: PerformanceStub = { kind: "status", status: 404, body: { detail: "no such pool" } };

async function mountPanel(positions: OpenPositionsStub, performance: PerformanceStub) {
  stubApi(HEALTH, [], { kind: "ok", body: [pool("bybit", "usdt-m", "USDT", BALANCE)] }, { [KEY]: performance }, undefined, {}, undefined, positions);
  const view = renderAt(<PoolPanel pool={pool("bybit", "usdt-m", "USDT", BALANCE)} />);
  await settle();
  return view;
}

describe("a pool with a position and no report (T13; K row 24)", () => {
  it("draws its list and no count: the list does not depend on the report", async () => {
    await mountPanel(answering([held("AAVEUSDT")]), NO_REPORT);

    const panel = await screen.findByTestId("pool-panel");
    expect(await within(panel).findByText("No performance report exists for this pool yet.")).toBeInTheDocument();
    expect(within(panel).queryByRole("table", { name: "Open positions" })).toBeInTheDocument();
    expect(within(panel).queryByText("AAVEUSDT")).toBeInTheDocument();
    expect(within(panel).queryByTestId("monthly-summary")).not.toBeInTheDocument();
    expect(panel.textContent).not.toMatch(/\d+ open/);
  });

  it("draws its list too when the report failed, and the list's own states stay its own", async () => {
    await mountPanel(answering([held("AAVEUSDT")]), { kind: "status", status: 500, body: { detail: "boom" } });

    const panel = await screen.findByTestId("pool-panel");
    await waitFor(() => expect(within(panel).queryByText("This pool's performance could not be loaded.")).toBeInTheDocument());
    expect(within(panel).queryByRole("table", { name: "Open positions" })).toBeInTheDocument();
    expect(within(panel).queryByTestId("monthly-summary")).not.toBeInTheDocument();
  });

  it("draws its list while the report is still loading", async () => {
    await mountPanel(answering([held("AAVEUSDT")]), { kind: "pending" });

    const panel = await screen.findByTestId("pool-panel");
    expect(within(panel).queryByRole("table", { name: "Open positions" })).toBeInTheDocument();
  });
});

describe("a pool with a report (T13)", () => {
  it("draws the open positions right under the balance, then the chart, then the month grid and its summary (L36)", async () => {
    await mountPanel(answering([held("AAVEUSDT")]), report());

    const panel = await screen.findByTestId("pool-panel");
    const header = within(panel).getByTestId("header-card");
    const positions = within(panel).getByRole("heading", { name: "Open positions" });
    const chart = within(panel).getByRole("heading", { name: "Compounded return" });
    const grid = within(panel).getByTestId("month-2026-9");
    const summary = within(panel).getByTestId("monthly-summary");
    const follows = (a: Element, b: Element) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(follows(header, positions)).toBe(true);
    expect(follows(positions, chart)).toBe(true);
    expect(follows(chart, grid)).toBe(true);
    expect(follows(grid, summary)).toBe(true);
  });

  it("draws no open positions card when the pool holds nothing: the header card's count says 0 (L36)", async () => {
    await mountPanel(answering([]), report());

    const panel = await screen.findByTestId("pool-panel");
    expect(within(panel).queryByRole("heading", { name: "Open positions" })).not.toBeInTheDocument();
    expect(within(panel).queryByText("No open position.")).not.toBeInTheDocument();
    expect(within(panel).getByTestId("header-card")).toHaveTextContent("Skipped openings—0 of 0");
  });
});

describe("the chart range is one for the whole panel (owner decision 68 Q2)", () => {
  const SECOND = pool("bybit", "inverse", "BTC", BALANCE);

  async function mountTwo() {
    stubApi(
      HEALTH,
      [],
      { kind: "ok", body: [pool("bybit", "usdt-m", "USDT", BALANCE), SECOND] },
      { [KEY]: report(), "bybit/inverse/BTC": { kind: "ok", body: emptyPerformance("bybit", "inverse", "BTC") } },
      undefined,
      {},
      undefined,
      answering([]),
    );
    const view = renderAt(
      <>
        <PoolPanel pool={pool("bybit", "usdt-m", "USDT", BALANCE)} />
        <PoolPanel pool={SECOND} />
      </>,
    );
    await settle();
    return view;
  }

  it("shows the range chosen on one pool on every other pool", async () => {
    await mountTwo();
    const [first, second] = screen.getAllByTestId("pool-panel");
    expect(within(first as HTMLElement).getByRole("radio", { name: "30D" })).toBeChecked();

    await act(async () => within(first as HTMLElement).getByRole("radio", { name: "1Y" }).click());

    expect(within(first as HTMLElement).getByRole("radio", { name: "1Y" })).toBeChecked();
    expect(within(second as HTMLElement).getByRole("radio", { name: "1Y" })).toBeChecked();
    expect(within(second as HTMLElement).getByRole("radio", { name: "30D" })).not.toBeChecked();
  });

  it("keeps the range after the panels are left and come back", async () => {
    const view = await mountTwo();
    await act(async () => screen.getAllByRole("radio", { name: "1Y" })[0]?.click());
    view.unmount();

    await mountTwo();

    expect(screen.getAllByRole("radio", { name: "1Y" }).map((radio) => radio.getAttribute("aria-checked"))).toEqual(["true", "true"]);
  });
});

describe("a pool panel has no slot between the chart and the grid (cd.2.20; spec 'The Overview Has No Decision Rail...')", () => {
  it("ignores a betweenChartAndGrid prop: its node is not drawn and the grid follows the chart directly", async () => {
    // Spread, so that the prop the panel no longer declares is passed without a type error: a caller of
    // the old API would otherwise find its node drawn between the chart and the grid.
    const removed = { betweenChartAndGrid: <p data-testid="between">between the chart and the grid</p> };
    stubApi(HEALTH, [], { kind: "ok", body: [pool("bybit", "usdt-m", "USDT", BALANCE)] }, { [KEY]: report() }, undefined, {}, undefined, answering([]));
    renderAt(<PoolPanel pool={pool("bybit", "usdt-m", "USDT", BALANCE)} {...removed} />);
    await settle();

    const panel = await screen.findByTestId("pool-panel");
    expect(within(panel).queryByTestId("between")).not.toBeInTheDocument();
    const chartCard = within(panel).getByRole("heading", { name: "Compounded return" }).closest("section") as HTMLElement;
    expect(chartCard.nextElementSibling).toContainElement(within(panel).getByTestId("month-2026-9"));
  });
});

describe("the Overview asks for the open positions once (T22)", () => {
  it("shares one request between the panel's count and its list", async () => {
    const api = stubApi(
      HEALTH,
      [],
      { kind: "ok", body: [pool("bybit", "usdt-m", "USDT", BALANCE)] },
      { [KEY]: report() },
      undefined,
      {},
      undefined,
      answering([held("AAVEUSDT")]),
    );
    renderAt(<PoolPanel pool={pool("bybit", "usdt-m", "USDT", BALANCE)} />);
    await settle();

    expect(await screen.findByTestId("monthly-summary")).toHaveTextContent("1 open");
    expect(api.mock.calls.filter(([url]) => String(url).endsWith("/positions/open"))).toHaveLength(1);
    expect(api.unexpected).toEqual([]);
  });
});

describe("the count in the summary line (T13; spec 'The Overview's Count Says How Many Are Open And How Many Of Them Are Dry Run')", () => {
  const LEFT_OUT = { excluded: { ...emptyPerformance("bybit", "usdt-m", "USDT").excluded, open_trade_count: 4 } };

  async function summaryOf(positions: OpenPositionsStub, performance: PerformanceStub = report(LEFT_OUT)): Promise<string> {
    await mountPanel(positions, performance);
    const summary = await screen.findByTestId("monthly-summary");
    return summary.textContent ?? "";
  }

  it("counts every position of the pool, a position of both origins in the total and not among the dry run", async () => {
    const text = await summaryOf(
      answering([held("AAVEUSDT", USDT_POOL, { origin: "live" }), held("SFPUSDT", USDT_POOL, { origin: "rehearsal" }), held("STXUSDT", USDT_POOL, { origin: "mixed" })]),
    );

    expect(text).toContain("3 open, 1 of them dry run");
    expect(text).not.toContain("not in the curve");
  });

  it("writes 'N open' when no position is dry run", async () => {
    const text = await summaryOf(answering([held("AAVEUSDT"), held("STXUSDT")]));

    expect(text.endsWith("2 open")).toBe(true);
  });

  it("counts a dry-run position although the curve leaves nothing out", async () => {
    const text = await summaryOf(answering([held("SFPUSDT", USDT_POOL, { origin: "rehearsal" })]), report());

    expect(text).toContain("1 open, dry run");
  });

  it("writes no part about open positions when the pool holds none, whatever the curve leaves out", async () => {
    const text = await summaryOf(answering([]));

    expect(text).not.toContain("open");
  });

  it("counts the pool's own positions only: another pool's, even of the same exchange, are not in it (rule 7)", async () => {
    const text = await summaryOf(answering([held("AAVEUSDT"), held("BTCUSD", BTC_POOL), held("ETHUSDT", { ...USDT_POOL, settlement_currency: "USDC" })]));

    expect(text.endsWith("1 open")).toBe(true);
    expect(text).not.toContain("3 open");
    expect(text).not.toContain("2 open");
  });

  it("reads in Spanish, with the fixed Spanish of section I", async () => {
    await act(() => i18n.changeLanguage("es"));
    const text = await summaryOf(answering([held("AAVEUSDT"), held("SFPUSDT", USDT_POOL, { origin: "rehearsal" })]));

    expect(text).toContain("2 abiertas, 1 de ellas en simulación");
    expect(text).not.toContain("fuera de la curva");
  });

  it("writes no part about open positions while the read is loading", async () => {
    const text = await summaryOf({ kind: "pending" });

    expect(text).not.toContain("open");
  });

  it("writes no part about open positions when the read failed, old or new", async () => {
    const text = await summaryOf({ kind: "status", status: 500, body: { detail: "down" } });

    expect(text).not.toContain("open");
    expect(text).not.toContain("not in the curve");
  });
});

describe("a position in no panel's pool (T13; K row 26; owner decision Q7, 2026-10-13)", () => {
  it("is in no list: the Overview draws nothing for it and no line says so", async () => {
    stubApi(
      HEALTH,
      [],
      { kind: "ok", body: [pool("bybit", "usdt-m", "USDT", BALANCE)] },
      { [KEY]: report() },
      undefined,
      {},
      undefined,
      answering([held("AAVEUSDT"), held("BTCUSD", BTC_POOL, { strategy_name: "Stray strategy" })]),
    );
    renderAt(<OverviewPage />);
    await settle();

    const panel = await screen.findByTestId("pool-panel");
    expect(within(panel).queryByText("AAVEUSDT")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("BTCUSD");
    expect(document.body.textContent).not.toContain("Stray strategy");
    expect(document.body.textContent).not.toMatch(/no tab|no panel|not on this/i);
  });
});
