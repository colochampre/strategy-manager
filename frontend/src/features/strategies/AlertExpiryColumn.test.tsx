import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import i18n from "@/shared/i18n";
import {
  emptyPerformance,
  jsonResponse,
  lock,
  pool,
  renderAt,
  resetExchangeScope,
  stubApi,
  unlock,
} from "@/test/harness";
import type { ExtraRoute } from "@/test/harness";

const HEALTH = { kind: "ok", body: { status: "ok", dry_run: true } } as const;
const POOLS = { kind: "ok", body: [pool("bybit", "usdt-m"), pool("binance", "usdt-m")] } as const;
/** 30 Nov 2026, in the viewer's own time: "today" for every date below. */
const TODAY = new Date(2026, 10, 30, 15, 30);

const NOTICE_EN =
  "Renew the alert in TradingView and enter the new date here. We will notify you in Notifications 7 days before and on the same day.";
const NOTICE_ES =
  "Renueve la alerta en TradingView y cargue aquí la nueva fecha. Le avisaremos en Notificaciones 7 días antes y el mismo día.";

function strategy(id: string, name: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    name,
    exchange: "bybit",
    venue: "usdt-m",
    settlement_currency: "USDT",
    fill_mode: "SKIP",
    subscription: null,
    enabled: true,
    archived_at: null,
    allowed_pairs: ["SOLUSDT"],
    uptime: { seconds: 3600, first_enabled_at: "2026-09-18T10:00:00Z", baseline: false },
    visibility: "PRIVATE",
    share_token: null,
    secret_last4: "x4F2",
    description: null,
    subscribers: 0,
    live_subscribers: 0,
    created_at: "2026-09-01T10:00:00Z",
    capital: null,
    stop_loss_pct: "10.00",
    tv_alert_expires_on: null,
    ...overrides,
  };
}

const IDS = {
  later: "11111111-1111-4111-8111-111111111111",
  eight: "22222222-2222-4222-8222-222222222222",
  seven: "33333333-3333-4333-8333-333333333333",
  today: "44444444-4444-4444-8444-444444444444",
  late: "55555555-5555-4555-8555-555555555555",
  none: "66666666-6666-4666-8666-666666666666",
  old: "77777777-7777-4777-8777-777777777777",
};

function rows() {
  return [
    strategy(IDS.later, "Later", { tv_alert_expires_on: "2026-12-30" }),
    strategy(IDS.eight, "Eight", { tv_alert_expires_on: "2026-12-08" }),
    strategy(IDS.seven, "Seven", { tv_alert_expires_on: "2026-12-07" }),
    strategy(IDS.today, "Today", { tv_alert_expires_on: "2026-11-30" }),
    strategy(IDS.late, "Late", { tv_alert_expires_on: "2026-11-28" }),
    strategy(IDS.none, "None", { tv_alert_expires_on: null }),
  ];
}

interface Patch {
  id: string;
  body: unknown;
}

interface ApiOptions {
  patchStatus?: number;
  /** Holds every figures request until it settles, then fails them: the row's figures collapse into one cell. */
  performanceFailsAfter?: Promise<void>;
}

/** A backend double: lists honour `include_archived`; a PATCH is recorded and answers the row with the body merged. */
function api(list: Array<ReturnType<typeof strategy>>, options: ApiOptions = {}) {
  const patches: Patch[] = [];
  const route: ExtraRoute = (url, init) => {
    const parsed = new URL(url, "http://localhost");
    const method = init?.method ?? "GET";
    const performance = /\/performance\/strategies\/([^/]+)$/.test(parsed.pathname);
    if (performance && options.performanceFailsAfter !== undefined) {
      return options.performanceFailsAfter.then(() => jsonResponse({ detail: "no" }, 500));
    }
    if (performance) return Promise.resolve(jsonResponse(emptyPerformance("bybit", "usdt-m", "USDT")));
    if (!/\/strategies(\/[^/]+)?$/.test(parsed.pathname)) return undefined;
    if (method === "PATCH") {
      const id = parsed.pathname.split("/").pop() ?? "";
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      patches.push({ id, body });
      if (options.patchStatus !== undefined) return Promise.resolve(jsonResponse({ detail: "no" }, options.patchStatus));
      return Promise.resolve(jsonResponse({ ...list.find((row) => row.id === id), ...body }));
    }
    const includeArchived = parsed.searchParams.get("include_archived") === "true";
    return Promise.resolve(jsonResponse(list.filter((row) => includeArchived || row.archived_at === null)));
  };
  return { patches, route };
}

async function openList(list = rows(), options: ApiOptions = {}) {
  const double = api(list, options);
  stubApi(HEALTH, [], POOLS, {}, double.route);
  renderAt(<AppRoutes />, "/strategies/authored");
  await screen.findAllByTestId("strategy-row");
  return double;
}

function rowOf(name: string): HTMLElement {
  const row = screen.getAllByTestId("strategy-row").find((candidate) => within(candidate).queryByRole("link", { name }) !== null);
  if (row === undefined) throw new Error(`no row for ${name}`);
  return row;
}

/** What a row's Expiry cell draws: the button, or the read-only date of an archived strategy. */
const cellOf = (name: string) => rowOf(name).querySelector("[data-testid='strategy-expiry']") as HTMLElement;
const buttonOf = (name: string) => within(cellOf(name)).getByRole("button");

beforeEach(() => {
  unlock();
  resetExchangeScope();
  vi.useFakeTimers({ toFake: ["Date"], now: TODAY });
});
afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  lock();
  await i18n.changeLanguage("en");
});

describe("the Expiry column of My strategies (MT.1, ex13, L18)", () => {
  it("sits before the Enable/Disable column, and its header says in a tooltip what the date is", async () => {
    await openList();

    const table = screen.getByRole("table");
    const heads = within(table).getAllByRole("columnheader").map((head) => head.textContent);
    expect(heads.slice(-2)).toEqual(["Expiry", "Actions"]);
    fireEvent.mouseEnter(within(table).getByText("Expiry"));
    expect(screen.getByRole("tooltip")).toHaveTextContent(
      "Expiry of the TradingView alert. We will tell you in Notifications 7 days before and on the same day.",
    );
    // Near the table's right end, a note opened rightwards widened what the table scrolls (seen in production):
    // it opens leftwards from the head's right edge, as the other noted heads do.
    expect(screen.getByRole("tooltip")).toHaveClass("right-0");
    expect(screen.getByRole("tooltip")).not.toHaveClass("left-0");
  });

  it("writes a date more than a week out in ink-2, with its calendar icon", async () => {
    await openList();

    const later = buttonOf("Later");
    expect(later).toHaveTextContent("Dec 30, 2026");
    expect(later).toHaveClass("text-ink-2");
    expect(later).not.toHaveClass("text-decision");
    expect(later.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(later).toHaveAttribute("title", "Expires on Dec 30, 2026, in 30 days. Click to update the date.");
    expect(buttonOf("Eight")).toHaveClass("text-ink-2");
  });

  it("writes it in amber from 7 days out, today included", async () => {
    await openList();

    const seven = buttonOf("Seven");
    expect(seven).toHaveTextContent("Dec 7, 2026");
    expect(seven).toHaveClass("text-decision");
    expect(seven).toHaveAttribute("title", "Expires in 7 days. Click to update the date.");
    const today = buttonOf("Today");
    expect(today).toHaveTextContent("Nov 30, 2026");
    expect(today).toHaveClass("text-decision");
    expect(today).toHaveAttribute("title", "Expires today. Click to update the date.");
  });

  it("says Expired in red once the date has passed, with the date and the days in the tooltip", async () => {
    await openList();

    const late = buttonOf("Late");
    expect(late).toHaveTextContent("Expired");
    expect(late).not.toHaveTextContent("Nov 28");
    expect(late).toHaveClass("text-loss");
    expect(late).toHaveAttribute("title", "Expired on Nov 28, 2026, 2 days ago. Click to update the date.");
  });

  it("says Load in the gain tone when there is no date", async () => {
    await openList();

    const none = buttonOf("None");
    expect(none).toHaveTextContent("Load");
    expect(none).toHaveClass("text-gain");
    expect(none).toHaveAttribute("title", "No date loaded. Click to load it.");
  });

  it("counts the days from the viewer's own calendar date, late in the evening too", async () => {
    vi.setSystemTime(new Date(2026, 10, 30, 23, 59));
    await openList([strategy(IDS.today, "Today", { tv_alert_expires_on: "2026-12-01" })]);

    expect(buttonOf("Today")).toHaveAttribute("title", "Expires in 1 day. Click to update the date.");
  });

  it("tells it in Spanish: the date, Venció, Cargar and the tooltips", async () => {
    await i18n.changeLanguage("es");
    await openList();

    expect(buttonOf("Later")).toHaveTextContent("30 dic 2026");
    expect(buttonOf("Seven")).toHaveAttribute("title", "Vence en 7 días. Clic para actualizar la fecha.");
    expect(buttonOf("Today")).toHaveAttribute("title", "Vence hoy. Clic para actualizar la fecha.");
    expect(buttonOf("Late")).toHaveTextContent("Venció");
    expect(buttonOf("Late")).toHaveAttribute("title", "Venció el 28 nov 2026, hace 2 días. Clic para actualizar la fecha.");
    expect(buttonOf("None")).toHaveTextContent("Cargar");
    expect(buttonOf("None")).toHaveAttribute("title", "Sin fecha cargada. Clic para cargarla.");
    const head = within(screen.getByRole("table")).getByText("Vencimiento");
    fireEvent.mouseEnter(head);
    expect(screen.getByRole("tooltip")).toHaveTextContent(
      "Vencimiento de la alerta de TradingView. Le avisaremos en Notificaciones 7 días antes y el mismo día.",
    );
  });
});

describe("the panel the cell opens", () => {
  it("opens on a click with the date, the state line, the notice and Remove, Cancel and Save", async () => {
    await openList();

    fireEvent.click(buttonOf("Seven"));

    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Seven" });
    expect(within(dialog).getByText("Expiry of the TradingView alert")).toBeInTheDocument();
    const input = within(dialog).getByLabelText("Alert expiry date of Seven") as HTMLInputElement;
    expect(input).toHaveAttribute("type", "date");
    expect(input.value).toBe("2026-12-07");
    const state = within(dialog).getByText("Expires in 7 days.");
    expect(state).toHaveClass("text-decision");
    expect(dialog).toHaveTextContent(NOTICE_EN);
    expect(within(dialog).getByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  it("hangs under its own cell, as ex13 draws it, where the browser can anchor it, with no backdrop there", async () => {
    await openList();
    const seven = buttonOf("Seven");
    expect(seven).not.toHaveClass("[anchor-name:--alert-expiry]");

    fireEvent.click(seven);

    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Seven" });
    // Only the open cell names the anchor: one name on several cells would anchor the panel to the last of them.
    expect(seven).toHaveClass("[anchor-name:--alert-expiry]");
    expect(buttonOf("Later")).not.toHaveClass("[anchor-name:--alert-expiry]");
    expect(dialog).toHaveClass(
      "supports-[position-anchor:--a]:[position-anchor:--alert-expiry]",
      "supports-[position-anchor:--a]:top-[calc(anchor(bottom)+6px)]",
      "supports-[position-anchor:--a]:right-[anchor(right)]",
      "supports-[position-anchor:--a]:[position-try-fallbacks:flip-block]",
      "supports-[position-anchor:--a]:backdrop:bg-transparent",
    );
  });

  it("says in red that a date that has passed leaves the strategy without signals", async () => {
    await openList();

    fireEvent.click(buttonOf("Late"));

    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Late" });
    const state = within(dialog).getByText("Expired 2 days ago: the strategy receives no signals.");
    expect(state).toHaveClass("text-loss");
    expect(dialog).toHaveTextContent(NOTICE_EN);
  });

  it("says a date further out in ink-2, and a missing one opens empty with no Remove", async () => {
    await openList();

    fireEvent.click(buttonOf("Later"));
    const first = await screen.findByRole("dialog", { name: "Alert expiry of Later" });
    expect(within(first).getByText("Expires in 30 days.")).not.toHaveClass("text-decision", "text-loss");
    fireEvent.click(within(first).getByRole("button", { name: "Cancel" }));

    fireEvent.click(buttonOf("None"));
    const second = await screen.findByRole("dialog", { name: "Alert expiry of None" });
    expect((within(second).getByLabelText("Alert expiry date of None") as HTMLInputElement).value).toBe("");
    expect(within(second).getByText("No date loaded.")).toBeInTheDocument();
    expect(within(second).queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(within(second).getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("saves the new date with only that field and closes", async () => {
    const double = await openList();
    fireEvent.click(buttonOf("Later"));
    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Later" });

    fireEvent.change(within(dialog).getByLabelText("Alert expiry date of Later"), { target: { value: "2027-02-01" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(double.patches).toHaveLength(1));
    expect(double.patches[0]).toEqual({ id: IDS.later, body: { tv_alert_expires_on: "2027-02-01" } });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("loads a first date for a strategy that had none", async () => {
    const double = await openList();
    fireEvent.click(buttonOf("None"));
    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of None" });

    fireEvent.change(within(dialog).getByLabelText("Alert expiry date of None"), { target: { value: "2026-12-20" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(double.patches).toHaveLength(1));
    expect(double.patches[0]).toEqual({ id: IDS.none, body: { tv_alert_expires_on: "2026-12-20" } });
  });

  it("removes the date by sending null", async () => {
    const double = await openList();
    fireEvent.click(buttonOf("Late"));
    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Late" });

    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(double.patches).toHaveLength(1));
    expect(double.patches[0]).toEqual({ id: IDS.late, body: { tv_alert_expires_on: null } });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("sends nothing on Cancel, and the cell keeps its date", async () => {
    const double = await openList();
    fireEvent.click(buttonOf("Later"));
    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Later" });
    fireEvent.change(within(dialog).getByLabelText("Alert expiry date of Later"), { target: { value: "2027-02-01" } });

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(double.patches).toEqual([]);
    expect(buttonOf("Later")).toHaveTextContent("Dec 30, 2026");
  });

  it.each([
    ["Escape", () => fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })],
    ["the browser's cancel", () => fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }))],
  ])("sends nothing and closes on %s", async (_name, dismiss) => {
    const double = await openList();
    fireEvent.click(buttonOf("Later"));
    await screen.findByRole("dialog", { name: "Alert expiry of Later" });

    dismiss();

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(double.patches).toEqual([]);
  });

  it("says so when the server refuses, keeps the panel open and shows nothing as saved", async () => {
    const double = await openList(rows(), { patchStatus: 422 });
    fireEvent.click(buttonOf("None"));
    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of None" });

    fireEvent.change(within(dialog).getByLabelText("Alert expiry date of None"), { target: { value: "2026-12-20" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByText("The date could not be saved. Try again.")).toBeInTheDocument();
    expect(double.patches).toHaveLength(1);
    expect(screen.getByRole("dialog", { name: "Alert expiry of None" })).toBeInTheDocument();
  });

  it("stays open, with what was typed, when the row's figures fail to load under it", async () => {
    let fail!: () => void;
    const performanceFailsAfter = new Promise<void>((resolve) => {
      fail = resolve;
    });
    await openList(rows(), { performanceFailsAfter });
    fireEvent.click(buttonOf("Later"));
    const dialog = await screen.findByRole("dialog", { name: "Alert expiry of Later" });
    fireEvent.change(within(dialog).getByLabelText("Alert expiry date of Later"), { target: { value: "2027-02-01" } });

    await act(async () => {
      fail();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(within(rowOf("Later")).getByText("This strategy's figures could not be loaded.")).toBeInTheDocument(),
    );

    expect(screen.queryByRole("dialog", { name: "Alert expiry of Later" })).toBe(dialog);
    expect((within(dialog).getByLabelText("Alert expiry date of Later") as HTMLInputElement).value).toBe("2027-02-01");
  });

  it("tells the state and the notice in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    await openList();

    fireEvent.click(buttonOf("Late"));

    const dialog = await screen.findByRole("dialog", { name: "Vencimiento de la alerta de Late" });
    expect(within(dialog).getByText("Vencimiento de la alerta de TradingView")).toBeInTheDocument();
    expect(within(dialog).getByText("Venció hace 2 días: la estrategia no recibe señales.")).toHaveClass("text-loss");
    expect(dialog).toHaveTextContent(NOTICE_ES);
    expect(within(dialog).getByRole("button", { name: "Quitar" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancelar" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Guardar" })).toBeInTheDocument();
  });
});

describe("an archived strategy", () => {
  it("shows its date read-only, and a dash when it has none", async () => {
    await openList([
      strategy(IDS.later, "Later", { tv_alert_expires_on: "2026-12-30" }),
      strategy(IDS.old, "Old", { archived_at: "2026-09-01T00:00:00Z", enabled: false, tv_alert_expires_on: "2026-11-28" }),
      strategy(IDS.none, "Gone", { archived_at: "2026-09-01T00:00:00Z", enabled: false }),
    ]);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Show archived" }));
    });
    await screen.findByRole("link", { name: "Old" });

    expect(within(cellOf("Old")).queryByRole("button")).not.toBeInTheDocument();
    expect(cellOf("Old")).toHaveTextContent("Nov 28, 2026");
    expect(cellOf("Gone")).toHaveTextContent("—");
    expect(within(cellOf("Gone")).queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("the Enable/Disable column, after the new one", () => {
  it("still asks before it disables a strategy", async () => {
    await openList([strategy(IDS.later, "Later", { tv_alert_expires_on: "2026-12-30" })]);

    fireEvent.click(within(rowOf("Later")).getByRole("button", { name: "Disable Later" }));

    expect(await screen.findByRole("dialog", { name: "Disable Later?" })).toBeInTheDocument();
  });
});
