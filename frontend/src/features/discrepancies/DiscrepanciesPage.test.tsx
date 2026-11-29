import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DiscrepanciesPage } from "@/features/discrepancies/DiscrepanciesPage";
import i18n from "@/shared/i18n";
import { useExchangeStore } from "@/shared/scope/exchange-store";
import {
  booking,
  confirmedBody,
  discrepancy,
  lock,
  renderAt,
  resetExchangeScope,
  setViewport,
  stubApi,
  unlock,
} from "@/test/harness";
import type { ConfirmedStub } from "@/test/harness";

/**
 * The page's read states (spec "The Discrepancies Page States Its Read And Never Reads As An All-Clear Without
 * Having Looked"; owner decision 66; prototype examples 4, 6, 8, 9 and 10). K row 8: a failed read is never an
 * all-clear. K row 14: dry run is never an all-clear.
 */

const HEALTH = { kind: "ok", body: { status: "ok", dry_run: false } } as const;
const ALL_CLEAR = "Nothing needs you. The venue agrees with the ledger on every confirmed comparison.";
const NO_BOOKING = "No booking in the last 30 days.";
const FAILED = "Discrepancies could not be read, so this page cannot say whether anything needs you.";
const DRY_RUN = "Nothing is compared with the venue for you: you are in simulation with nothing real, or the brake is on.";

function mountPage(confirmed: ConfirmedStub, path = "/discrepancies") {
  const fetchMock = stubApi(HEALTH, [], undefined, {}, undefined, {}, undefined, undefined, confirmed);
  renderAt(<DiscrepanciesPage />, path);
  return fetchMock;
}

function sectionNames(): string[] {
  return screen.queryAllByRole("heading", { level: 2 }).map((heading) => heading.textContent ?? "");
}

beforeEach(() => {
  unlock();
});
afterEach(async () => {
  vi.unstubAllGlobals();
  lock();
  await i18n.changeLanguage("en");
});

describe("the read states", () => {
  it("says it is reading while the first read has not answered, with no list and no all-clear", () => {
    mountPage({ kind: "pending" });

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Reading discrepancies…");
    expect(screen.getByRole("heading", { level: 1, name: "Discrepancies" })).toBeInTheDocument();
    expect(sectionNames()).toEqual([]);
    expect(screen.queryByText(/Nothing needs you/)).not.toBeInTheDocument();
    expect(screen.queryByText(NO_BOOKING)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Read again" })).not.toBeInTheDocument();
  });

  it.each([
    ["a 500", { kind: "status", status: 500, body: { detail: "down" } } as const],
    ["a 404 from an API that predates the route", { kind: "status", status: 404, body: { detail: "Not Found" } } as const],
    ["a network error", { kind: "network-error" } as const],
    ["a body that is not the shape", { kind: "ok", body: { read_at: "2026-10-16T21:40:03Z" } } as const],
  ])("never says nothing needs the owner after a first read that failed with %s", async (_name, stub) => {
    mountPage(stub);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(FAILED);
    expect(alert).toHaveClass("text-loss");
    expect(screen.getByRole("button", { name: "Read again" })).toBeInTheDocument();
    expect(sectionNames()).toEqual([]);
    expect(screen.queryByText(/Nothing needs you/)).not.toBeInTheDocument();
    expect(screen.queryByText(NO_BOOKING)).not.toBeInTheDocument();
  });

  it("reads again when the button is pressed after a failure, and then draws what it read", async () => {
    mountPage({
      kind: "sequence",
      stubs: [{ kind: "status", status: 500, body: { detail: "down" } }, { kind: "ok", body: confirmedBody() }],
    });
    await screen.findByRole("alert");

    fireEvent.click(screen.getByRole("button", { name: "Read again" }));

    expect(await screen.findByText(ALL_CLEAR)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the last lists after a failed refresh, with Last read in loss and since when it could not be refreshed", async () => {
    mountPage({
      kind: "sequence",
      stubs: [
        { kind: "ok", body: confirmedBody({ read_at: "2026-10-16T21:38:12Z", needs_owner: [discrepancy()] }) },
        { kind: "status", status: 500, body: { detail: "down" } },
      ],
    });
    expect(await screen.findByText("21:38:12 UTC")).toBeInTheDocument();
    expect(screen.queryByText(/could not be refreshed/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Read again" }));

    const stale = await screen.findByText("Could not be refreshed since 21:38:12 UTC.");
    expect(stale).toHaveClass("text-loss");
    expect(screen.getByText("Last read")).toHaveClass("text-loss");
    expect(screen.getByText("21:38:12 UTC")).toHaveClass("text-loss");
    expect(sectionNames()).toEqual(["Needs you", "Booked automatically"]);
    expect(screen.queryByText(/Nothing needs you/)).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("writes the time of the last read in UTC, with no loss colour while the read is good", async () => {
    mountPage({ kind: "ok", body: confirmedBody() });

    const time = await screen.findByText("21:40:03 UTC");
    expect(time).not.toHaveClass("text-loss");
    expect(screen.getByText("Last read")).not.toHaveClass("text-loss");
    expect(screen.getByRole("button", { name: "Read again" })).toBeInTheDocument();
  });

  it("says the comparison does not run in dry run, and draws no list even when the route holds rows (note N3)", async () => {
    mountPage({
      kind: "ok",
      body: confirmedBody({
        dry_run: true,
        needs_owner: [discrepancy()],
        being_booked: [discrepancy({ reason: null })],
        booked: [booking()],
      }),
    });

    const sentence = await screen.findByText(DRY_RUN);
    expect(sentence).toHaveAttribute("role", "status");
    expect(sentence).toHaveClass("border-rule-strong");
    expect(sentence).not.toHaveClass("text-loss", "border-loss", "text-decision", "border-decision");
    expect(sectionNames()).toEqual([]);
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText(/Nothing needs you/)).not.toBeInTheDocument();
    expect(screen.queryByText(NO_BOOKING)).not.toBeInTheDocument();
    expect(screen.getByText("21:40:03 UTC")).toBeInTheDocument();
  });

  it("draws no list in dry run when the lists are empty either: it is never an all-clear", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ dry_run: true }) });

    await screen.findByText(DRY_RUN);
    expect(sectionNames()).toEqual([]);
    expect(screen.queryByText(/Nothing needs you/)).not.toBeInTheDocument();
  });

  it("draws both all-clear sentences, and no Being booked section, when nothing is in any list", async () => {
    mountPage({ kind: "ok", body: confirmedBody() });

    expect(await screen.findByText(ALL_CLEAR)).toBeInTheDocument();
    expect(screen.getByText(NO_BOOKING)).toBeInTheDocument();
    expect(sectionNames()).toEqual(["Needs you", "Booked automatically"]);
    expect(screen.getByText("The last 30 days, newest first, at most 100.")).toBeInTheDocument();
  });

  it("says only 'Nothing needs you.' while something is being booked and nothing needs the owner", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ being_booked: [discrepancy({ reason: null })] }) });

    expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
    expect(screen.queryByText(ALL_CLEAR)).not.toBeInTheDocument();
    expect(sectionNames()).toEqual(["Needs you", "Being booked", "Booked automatically"]);
    expect(screen.getByText("Nothing here needs you. If it cannot be booked, it moves to Needs you.")).toBeInTheDocument();
  });

  it("does not say 'Nothing needs you' when an item needs the owner", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [discrepancy()] }) });

    await screen.findByRole("heading", { level: 2, name: "Needs you" });
    await waitFor(() => expect(screen.getByText("21:40:03 UTC")).toBeInTheDocument());
    expect(screen.queryByText(/Nothing needs you/)).not.toBeInTheDocument();
  });

  it("draws the title, its sentence, the read line and then the sections in order", async () => {
    mountPage({
      kind: "ok",
      body: confirmedBody({
        needs_owner: [discrepancy()],
        being_booked: [discrepancy({ reason: null })],
        booked: [booking()],
      }),
    });

    await screen.findByRole("heading", { level: 2, name: "Booked automatically" });
    expect(sectionNames()).toEqual(["Needs you", "Being booked", "Booked automatically"]);
    const title = screen.getByRole("heading", { level: 1, name: "Discrepancies" });
    const lede = screen.getByText(
      "Where the exchange and the ledger still disagree after repeated comparisons. A close the system can attribute to one strategy is booked automatically; the rest is listed under Needs you.",
    );
    const read = screen.getByText("Last read");
    const [needs, being, booked] = screen.getAllByRole("heading", { level: 2 }) as [HTMLElement, HTMLElement, HTMLElement];
    const inOrder = [title, lede, read, needs, being, booked];
    for (let index = 1; index < inOrder.length; index += 1) {
      const before = inOrder[index - 1] as HTMLElement;
      const after = inOrder[index] as HTMLElement;
      expect(before.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it("draws each of the three sections as a card holding a table named by its title, with its note under the title (RD.10)", async () => {
    mountPage({
      kind: "ok",
      body: confirmedBody({
        needs_owner: [discrepancy()],
        being_booked: [discrepancy({ reason: null })],
        booked: [booking()],
      }),
    });

    await screen.findByRole("heading", { level: 2, name: "Booked automatically" });
    for (const name of ["Needs you", "Being booked", "Booked automatically"]) {
      const section = screen.getByRole("heading", { level: 2, name }).closest("section") as HTMLElement;
      expect(section).toHaveClass("border", "border-rule", "bg-panel");
      expect(within(section).getByRole("table", { name })).toBeInTheDocument();
    }
    const note = screen.getByText("Nothing here needs you. If it cannot be booked, it moves to Needs you.");
    const being = screen.getByRole("heading", { level: 2, name: "Being booked" });
    const table = screen.getByRole("table", { name: "Being booked" });
    expect(being.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(note.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByTestId("report-section")).not.toBeInTheDocument();
  });

  it("counts each section in a chip beside its title, in the singular and the plural", async () => {
    mountPage({
      kind: "ok",
      body: confirmedBody({
        needs_owner: [discrepancy(), discrepancy()],
        being_booked: [discrepancy({ reason: null })],
        booked: [booking(), booking(), booking()],
      }),
    });

    await screen.findByRole("heading", { level: 2, name: "Booked automatically" });
    const chipOf = (name: string) => {
      const heading = screen.getByRole("heading", { level: 2, name });
      return heading.nextElementSibling?.textContent;
    };
    expect(chipOf("Needs you")).toBe("2 discrepancies");
    expect(chipOf("Being booked")).toBe("1 discrepancy");
    expect(chipOf("Booked automatically")).toBe("3 bookings");
  });

  it("counts in Spanish, and draws no chip on a section that says it is empty", async () => {
    await i18n.changeLanguage("es");
    mountPage({
      kind: "ok",
      body: confirmedBody({ needs_owner: [discrepancy()], booked: [] }),
    });

    const needs = await screen.findByRole("heading", { level: 2, name: "Requiere su atención" });
    expect(needs.nextElementSibling?.textContent).toBe("1 discrepancia");
    const booked = screen.getByRole("heading", { level: 2, name: "Registradas automáticamente" });
    expect(booked.nextElementSibling).toBeNull();
  });

  it("makes one request to the route (the badge and the page share it)", async () => {
    const fetchMock = mountPage({ kind: "ok", body: confirmedBody() });

    await screen.findByText(ALL_CLEAR);
    const requests = fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/reconciliation/confirmed"));
    expect(requests).toHaveLength(1);
  });
});

describe("the lists, grouped by exchange whatever tab was selected (owner decision 66 Q6)", () => {
  afterEach(() => {
    resetExchangeScope();
  });

  const BYBIT_ONE = discrepancy({ discrepancy_id: "41", exchange: "bybit", symbol: "SOLUSDT" });
  const BYBIT_TWO = discrepancy({
    discrepancy_id: "38",
    exchange: "bybit",
    symbol: "STXUSDT",
    reason: "SEVERAL_ALLOCATIONS",
  });
  const BINANCE = discrepancy({
    discrepancy_id: "44",
    exchange: "binance",
    symbol: "LINKUSDT",
    reason: null,
    kind: "NO_MATCHING_ALLOCATION",
    allocations: [],
  });

  /** The row groups of a section's table and the ids of the rows under each. */
  function groupsOf(sectionName: string): Array<{ exchange: string; ids: string[]; pairs: string[] }> {
    const section = screen.getByRole("heading", { level: 2, name: sectionName }).closest("section") as HTMLElement;
    return [...within(section).getByRole("table").querySelectorAll("tbody")].map((body) => ({
      exchange: (body.querySelector("th[scope='rowgroup']")?.textContent ?? "").trim(),
      ids: [...body.querySelectorAll("tr[id]")].map((row) => row.id),
      pairs: [...body.querySelectorAll("tr[id]")].map((row) => row.querySelectorAll("td")[1]?.textContent ?? ""),
    }));
  }

  it("draws the items of bybit and binance under their exchange with the bybit tab selected, and no tabs", async () => {
    useExchangeStore.setState({ selected: "bybit" });
    mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [BYBIT_ONE, BINANCE, BYBIT_TWO] }) });

    await screen.findByRole("heading", { level: 2, name: "Needs you" });
    expect(groupsOf("Needs you").map(({ exchange, pairs }) => ({ exchange, pairs }))).toEqual([
      { exchange: "BYBIT", pairs: ["SOLUSDT", "STXUSDT"] },
      { exchange: "BINANCE", pairs: ["LINKUSDT"] },
    ]);
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Exchanges" })).not.toBeInTheDocument();
  });

  it("gives every row the id the hash names", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [BYBIT_ONE, BINANCE] }) });

    await screen.findByRole("heading", { level: 2, name: "Needs you" });
    expect(groupsOf("Needs you").flatMap((group) => group.ids)).toEqual(["discrepancy-41", "discrepancy-44"]);
  });

  it("draws the rows being booked with a grey dot, grouped the same way, and the needs-you ones with the loss triangle", async () => {
    mountPage({
      kind: "ok",
      body: confirmedBody({
        needs_owner: [BINANCE],
        being_booked: [discrepancy({ discrepancy_id: "47", reason: null, exchange: "bybit" })],
      }),
    });

    await screen.findByRole("heading", { level: 2, name: "Being booked" });
    expect(groupsOf("Being booked")).toEqual([{ exchange: "BYBIT", ids: ["discrepancy-47"], pairs: ["SOLUSDT"] }]);
    const being = document.getElementById("discrepancy-47") as HTMLElement;
    const needs = document.getElementById("discrepancy-44") as HTMLElement;
    expect(within(being).getByRole("img", { name: "Being booked automatically." })).toBeInTheDocument();
    expect(within(being).queryByRole("img", { name: /What you can do/ })).not.toBeInTheDocument();
    expect(within(needs).getByRole("img", { name: /What you can do/ })).toBeInTheDocument();
    expect(within(needs).queryByRole("img", { name: "Being booked automatically." })).not.toBeInTheDocument();
  });

  it("draws one card per item, under their exchange, where the table does not fit, and no table", async () => {
    setViewport("narrow");
    mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [BYBIT_ONE, BYBIT_TWO, BINANCE] }) });

    await screen.findByRole("heading", { level: 2, name: "Needs you" });
    expect(screen.getAllByRole("article").map((article) => article.id)).toEqual([
      "discrepancy-41",
      "discrepancy-38",
      "discrepancy-44",
    ]);
    expect(screen.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual(["bybit", "binance"]);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  describe("reaching an item by its hash", () => {
    const scrollIntoView = vi.fn();

    beforeEach(() => {
      scrollIntoView.mockClear();
      Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, writable: true, value: scrollIntoView });
    });
    afterEach(() => {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    });

    it("scrolls the item the hash names into view once the read has drawn it, and only then", async () => {
      mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [BYBIT_ONE, BINANCE] }) }, "/discrepancies#discrepancy-44");

      await screen.findByRole("heading", { level: 2, name: "Needs you" });
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView.mock.contexts[0]).toBe(document.getElementById("discrepancy-44"));
    });

    it("does not scroll in dry run, where no item is drawn", async () => {
      mountPage({ kind: "ok", body: confirmedBody({ dry_run: true, needs_owner: [BINANCE] }) }, "/discrepancies#discrepancy-44");

      await screen.findByText(DRY_RUN);
      expect(scrollIntoView).not.toHaveBeenCalled();
    });
  });

  it("draws the bookings in a table named by the section, with the sentence, and not the empty sentence", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ booked: [booking(), booking({ exchange: "binance", symbol: "LINKUSDT" })] }) });

    const table = await screen.findByRole("table", { name: "Booked automatically" });
    expect(within(table).getAllByRole("columnheader")).toHaveLength(8);
    expect(screen.getByText("The last 30 days, newest first, at most 100.")).toBeInTheDocument();
    expect(screen.queryByText(NO_BOOKING)).not.toBeInTheDocument();
  });

  it("draws the Being booked section only when it holds an item", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [BYBIT_ONE] }) });

    await screen.findByRole("heading", { level: 2, name: "Needs you" });
    expect(sectionNames()).toEqual(["Needs you", "Booked automatically"]);
  });

  it("draws one row per item in the Needs-you list, as many as the badge counts", async () => {
    mountPage({ kind: "ok", body: confirmedBody({ needs_owner: [BYBIT_ONE, BYBIT_TWO, BINANCE] }) });

    await screen.findByRole("heading", { level: 2, name: "Needs you" });
    expect(groupsOf("Needs you").flatMap((group) => group.ids)).toHaveLength(3);
  });
});
