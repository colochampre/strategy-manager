import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { DiscrepancyTable } from "@/features/discrepancies/DiscrepancyTable";
import type { DiscrepancyVariant } from "@/features/discrepancies/DiscrepancyItem";
import type { ConfirmedDiscrepancy } from "@/shared/api/discrepancies";
import i18n from "@/shared/i18n";
import { discrepancy, renderAt } from "@/test/harness";

/**
 * The tables of "Needs you" and "Being booked" (RD.10, prototype ex18, approved L72): one row per discrepancy
 * under its exchange, the kind in a few words with its sentence in a tip, the mark of the row on its left.
 */

const READ_AT = "2026-10-16T21:40:03Z";
const HEADINGS = ["Confirmed (UTC)", "Pair", "What happened", "Exchange", "Ledger", "Difference", "Strategy", "User"];
const BY_HAND = "close it on the exchange by hand. The next comparison resolves it.";
const MANUAL = "ask for a manual reconciliation. Nothing in this panel can book it.";

function mount(items: ConfirmedDiscrepancy[], variant: DiscrepancyVariant = "needsYou") {
  renderAt(
    <>
      <h2 id="needs-title">Needs you</h2>
      <DiscrepancyTable items={items} variant={variant} readAt={READ_AT} labelledBy="needs-title" />
    </>,
  );
}

function rowOf(id: string): HTMLElement {
  const row = document.getElementById(`discrepancy-${id}`);
  if (row === null) throw new Error(`no row discrepancy-${id}`);
  return row;
}

function cellsOf(row: HTMLElement): string[] {
  return within(row)
    .getAllByRole("cell")
    .map((cell) => (cell.textContent ?? "").replace(/\s+/g, " ").trim());
}

/** The tip a trigger shows on hover. */
function tipOf(trigger: HTMLElement): string | null {
  fireEvent.mouseEnter(trigger);
  const text = screen.getByRole("tooltip").textContent;
  fireEvent.mouseLeave(trigger);
  return text;
}

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("the table", () => {
  it("draws the eight headings, named by the section's heading", () => {
    mount([discrepancy()]);

    const table = screen.getByRole("table", { name: "Needs you" });
    expect(within(table).getAllByRole("columnheader").map((heading) => heading.textContent)).toEqual(HEADINGS);
  });

  it("draws one row group per exchange, in the order the route names them, each row carrying the id the hash names", () => {
    mount([
      discrepancy({ discrepancy_id: "41", exchange: "bybit", symbol: "SOLUSDT" }),
      discrepancy({ discrepancy_id: "44", exchange: "binance", symbol: "LINKUSDT" }),
      discrepancy({ discrepancy_id: "38", exchange: "bybit", symbol: "STXUSDT" }),
    ]);

    const groups = [...screen.getByRole("table").querySelectorAll("tbody")].map((body) => ({
      name: (body.querySelector("th[scope='rowgroup']")?.textContent ?? "").trim(),
      ids: [...body.querySelectorAll("tr[id]")].map((row) => row.id),
    }));
    expect(groups).toEqual([
      { name: "BYBIT", ids: ["discrepancy-41", "discrepancy-38"] },
      { name: "BINANCE", ids: ["discrepancy-44"] },
    ]);
  });

  it("writes a row's confirmation, pair, kind, nets, difference, strategy and user", () => {
    mount([
      discrepancy({
        discrepancy_id: "41",
        symbol: "SOLUSDT",
        kind: "ATTRIBUTABLE_FULL_CLOSE",
        venue_net_base: "0",
        ledger_net_base: "0.5",
        confirmed_at: "2026-10-16T21:31:00Z",
        user_email: "tomas@example.com",
        allocations: [{ allocation_id: "a-1", strategy_id: "s-1", strategy_name: "SOL Breakout" }],
      }),
    ]);

    expect(cellsOf(rowOf("41"))).toEqual([
      "10/16/2026 21:31",
      "SOLUSDT",
      "Close not booked",
      "0 SOL",
      "0.5 SOL",
      "-0.5 SOL",
      "SOL Breakout",
      "tomas@example.com",
    ]);
  });

  it("signs a positive difference and writes the figures with the decimal comma in Spanish", async () => {
    await i18n.changeLanguage("es");
    mount([discrepancy({ discrepancy_id: "41", symbol: "AAVEUSDT", venue_net_base: "1.32", ledger_net_base: "0.5" })]);

    const cells = cellsOf(rowOf("41"));
    expect(cells.slice(3, 6)).toEqual(["1,32 AAVE", "0,5 AAVE", "+0,82 AAVE"]);
    expect(
      within(screen.getByRole("table")).getAllByRole("columnheader").map((heading) => heading.textContent),
    ).toEqual(["Confirmada (UTC)", "Par", "Qué pasa", "Exchange", "Libro mayor", "Diferencia", "Estrategia", "Usuario"]);
  });

  it("leaves the confirmation cell empty for an item with no confirmation time, rather than an invented one", () => {
    mount([discrepancy({ discrepancy_id: "41", confirmed_at: null })]);

    expect(cellsOf(rowOf("41"))[0]).toBe("");
  });
});

describe("the tips of the cells", () => {
  it("gives the venue and the pool as the pair's tip", () => {
    mount([discrepancy({ discrepancy_id: "41", venue: "usdt-m", settlement_currency: "USDT" })]);

    expect(tipOf(within(rowOf("41")).getByText("SOLUSDT"))).toBe("usdt-m · USDT");
  });

  it("gives the last comparison as the confirmation's tip, with its date when it is on another UTC day than the read", () => {
    mount([
      discrepancy({ discrepancy_id: "41", last_observed_at: "2026-10-16T21:39:42Z" }),
      discrepancy({ discrepancy_id: "42", last_observed_at: "2026-10-15T23:59:42Z" }),
    ]);

    expect(tipOf(within(rowOf("41")).getByText("10/16/2026 21:31"))).toBe("Last compared: 21:39:42 UTC");
    expect(tipOf(within(rowOf("42")).getByText("10/16/2026 21:31"))).toBe("Last compared: 10/15/2026 23:59:42 UTC");
  });

  it.each([
    ["NO_MATCHING_ALLOCATION", "Position with no strategy", "The venue holds a position no strategy opened."],
    ["AMBIGUOUS_PARTIAL_REDUCE", "Shared reduce", "The venue reduced a position several strategies share; which one cannot be told."],
    ["ATTRIBUTABLE_FULL_CLOSE", "Close not booked", "The venue closed a position the ledger holds open."],
    ["ATTRIBUTABLE_SINGLE_ALLOCATION", "Reduce of one strategy", "The venue reduced a position only one strategy holds."],
  ] as const)("says %s in a few words, with the whole sentence in its tip", (kind, short, sentence) => {
    mount([discrepancy({ discrepancy_id: "41", kind, reason: null })]);

    expect(tipOf(within(rowOf("41")).getByText(short))).toBe(sentence);
  });

  it("says the kinds in Spanish, in the words the owner approved", async () => {
    await i18n.changeLanguage("es");
    const kinds = ["NO_MATCHING_ALLOCATION", "ATTRIBUTABLE_FULL_CLOSE", "ATTRIBUTABLE_SINGLE_ALLOCATION", "AMBIGUOUS_PARTIAL_REDUCE"] as const;
    mount(kinds.map((kind, index) => discrepancy({ discrepancy_id: String(index), kind })));

    expect(kinds.map((_kind, index) => cellsOf(rowOf(String(index)))[2])).toEqual([
      "Posición sin estrategia",
      "Cierre sin registrar",
      "Reducción de una estrategia",
      "Reducción compartida",
    ]);
  });
});

describe("the mark on the left of what happened", () => {
  it.each([
    ["NOT_BOOKED", "ATTRIBUTABLE_FULL_CLOSE", "Could not be booked automatically."],
    ["SEVERAL_ALLOCATIONS", "ATTRIBUTABLE_FULL_CLOSE", "The venue closed a position several strategies share; one booking cannot split it."],
    ["NOT_BOOKABLE", "NO_MATCHING_ALLOCATION", "The venue holds a position no strategy opened."],
    [null, "AMBIGUOUS_PARTIAL_REDUCE", "The venue reduced a position several strategies share; which one cannot be told."],
  ] as const)("is a loss triangle on a Needs-you row whose tip is the reason %s, or the kind when it has none of its own", (reason, kind, sentence) => {
    mount([discrepancy({ discrepancy_id: "41", reason, kind })]);

    const mark = within(rowOf("41")).getByRole("img", { name: sentence });
    expect(mark).toHaveClass("text-loss");
    expect(tipOf(mark)).toBe(sentence);
  });

  it("is a grey dot on a row being booked, with the sentence that it is being booked, and never red", () => {
    mount([discrepancy({ discrepancy_id: "41", reason: "NOT_BOOKED" })], "beingBooked");

    const mark = within(rowOf("41")).getByRole("img", { name: "Being booked automatically." });
    expect(mark).not.toHaveClass("text-loss", "bg-loss");
    expect(mark.className).toContain("bg-ink-3");
    expect(tipOf(mark)).toBe("Being booked automatically.");
    expect(within(rowOf("41")).queryByRole("img", { name: /Could not be booked/ })).not.toBeInTheDocument();
  });
});

describe("what the owner can do", () => {
  it("is an (i) on a Needs-you row that says to close it by hand when no allocation matches", () => {
    mount([discrepancy({ discrepancy_id: "41", kind: "NO_MATCHING_ALLOCATION", reason: null, allocations: [] })]);

    const info = within(rowOf("41")).getByRole("img", { name: `What you can do: ${BY_HAND}` });
    expect(tipOf(info)).toBe(`What you can do: ${BY_HAND}`);
  });

  it("asks for a manual reconciliation on every other kind, in Spanish too", async () => {
    mount([discrepancy({ discrepancy_id: "41", kind: "AMBIGUOUS_PARTIAL_REDUCE", reason: null })]);
    expect(within(rowOf("41")).getByRole("img", { name: `What you can do: ${MANUAL}` })).toBeInTheDocument();
  });

  it("says it in Spanish, to usted", async () => {
    await i18n.changeLanguage("es");
    mount([discrepancy({ discrepancy_id: "41", kind: "ATTRIBUTABLE_FULL_CLOSE" })]);

    expect(
      within(rowOf("41")).getByRole("img", {
        // After the colon the sentence goes on in lower case, as ex18 writes it.
        name: "Qué puede hacer: pida una conciliación manual. Nada en este panel puede registrarla.",
      }),
    ).toBeInTheDocument();
  });

  it("offers nothing on a row being booked: nothing needs the owner", () => {
    mount([discrepancy({ discrepancy_id: "41" })], "beingBooked");

    expect(within(rowOf("41")).queryByRole("img", { name: /What you can do/ })).not.toBeInTheDocument();
  });
});

describe("the strategy cell", () => {
  it("reads 'No strategy' in the muted colour for an item with no allocation, and links nothing", () => {
    mount([discrepancy({ discrepancy_id: "41", allocations: [] })]);

    const cell = within(rowOf("41")).getByText("No strategy");
    expect(cell).toHaveClass("text-ink-3");
    expect(within(rowOf("41")).queryByRole("link")).not.toBeInTheDocument();
  });

  it("links one strategy's name to its page", () => {
    mount([
      discrepancy({
        discrepancy_id: "41",
        allocations: [{ allocation_id: "a-1", strategy_id: "s-1", strategy_name: "SOL Breakout" }],
      }),
    ]);

    expect(within(rowOf("41")).getByRole("link", { name: "SOL Breakout" })).toHaveAttribute("href", "/strategies/s-1");
  });

  it("reads 'unknown strategy' for a strategy whose row is missing (K row 13)", () => {
    mount([
      discrepancy({ discrepancy_id: "41", allocations: [{ allocation_id: "a-1", strategy_id: "s-1", strategy_name: null }] }),
    ]);

    expect(cellsOf(rowOf("41"))[6]).toBe("unknown strategy");
  });

  it("counts several strategies and names them in a tip", () => {
    mount([
      discrepancy({
        discrepancy_id: "41",
        allocations: [
          { allocation_id: "a-1", strategy_id: "s-1", strategy_name: "SOL Breakout" },
          { allocation_id: "a-2", strategy_id: "s-2", strategy_name: "Trend Rider 4h" },
        ],
      }),
    ]);

    const count = within(rowOf("41")).getByText("2 strategies");
    expect(tipOf(count)).toBe("SOL Breakout, Trend Rider 4h");
    expect(within(rowOf("41")).queryByRole("link")).not.toBeInTheDocument();
  });

  it("counts them in Spanish", async () => {
    await i18n.changeLanguage("es");
    mount([
      discrepancy({
        discrepancy_id: "41",
        allocations: [
          { allocation_id: "a-1", strategy_id: "s-1", strategy_name: "A" },
          { allocation_id: "a-2", strategy_id: "s-2", strategy_name: "B" },
        ],
      }),
    ]);

    expect(within(rowOf("41")).getByText("2 estrategias")).toBeInTheDocument();
  });
});
