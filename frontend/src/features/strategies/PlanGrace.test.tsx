import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import i18n from "@/shared/i18n";
import {
  heldSubscription,
  jsonResponse,
  myPlan,
  pool,
  renderAt,
  resetExchangeScope,
  stubApi,
  unlock,
} from "@/test/harness";

const POOLS = { kind: "ok", body: [pool("bybit", "usdt-m")] } as const;

/** Dec 3, 2026, UTC: three days into the grace of ex24, which runs until Dec 8. Only `Date` is faked. */
const NOW = new Date("2026-12-03T12:00:00Z");

function strategyRow() {
  return {
    id: "s-eth",
    name: "ETH Mean Reversion",
    exchange: "bybit",
    venue: "usdt-m",
    settlement_currency: "USDT",
    fill_mode: "SKIP",
    subscription: null,
    enabled: true,
    archived_at: null,
    allowed_pairs: ["ETHUSDT"],
    uptime: { seconds: 3600, first_enabled_at: "2026-10-21T10:00:00Z", baseline: false },
    visibility: "PRIVATE",
    share_token: null,
    secret_last4: "x4F2",
    description: null,
    subscribers: 0,
    live_subscribers: 0,
    created_at: "2026-10-21T10:00:00Z",
    capital: null,
    stop_loss_pct: "10.00",
  };
}

interface Served {
  puts: unknown[];
  gets: { plan: number; strategies: number; held: number };
}

/** The API of the two pages: the plan as `plan()` says now, the choice's PUT answered by `answer`, and the two lists. */
function serve(plan: () => unknown = () => myPlan(), answer: () => Response = () => jsonResponse(null, 204)): Served {
  const served: Served = { puts: [], gets: { plan: 0, strategies: 0, held: 0 } };
  stubApi({ kind: "ok", body: {} }, [], POOLS, {}, (url, init) => {
    if (url.endsWith("/api/me/plan/choice") && init?.method === "PUT") {
      served.puts.push(JSON.parse(String(init.body)));
      return Promise.resolve(answer());
    }
    if (url.endsWith("/api/me/plan")) {
      served.gets.plan += 1;
      return Promise.resolve(jsonResponse(plan()));
    }
    if (/\/api\/strategies(\?|$)/.test(url)) {
      served.gets.strategies += 1;
      return Promise.resolve(jsonResponse([strategyRow()]));
    }
    if (url.endsWith("/api/subscriptions/held")) {
      served.gets.held += 1;
      return Promise.resolve(jsonResponse([heldSubscription()]));
    }
    if (url.includes("/performance/strategies/")) return Promise.resolve(jsonResponse({ detail: "none" }, 404));
    if (url.endsWith("/api/public/strategies")) return Promise.resolve(jsonResponse([]));
    return undefined;
  });
  return served;
}

function openAuthored() {
  renderAt(<AppRoutes />, "/strategies/authored");
}

function openSubscriptions() {
  renderAt(<AppRoutes />, "/strategies");
}

beforeEach(() => {
  unlock();
  resetExchangeScope();
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
});

afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

const NOTICE = { name: "Your Pro plan expired on Dec 1, 2026. The grace lasts until Dec 8, 2026." };

describe("the amber notice of a plan in grace (PP.4, ex24)", () => {
  it("tells over My strategies when the plan lapsed, until when the grace runs, what Free allows and what is active", async () => {
    serve();
    openAuthored();

    const notice = await screen.findByRole("region", NOTICE);
    expect(notice).toHaveTextContent(
      "Until then everything keeps working. After that, with Free 2 own strategies and 2 subscriptions stay active; today you have 4 and 3. Choose which; if you do not, the oldest stay.",
    );
    expect(within(notice).getByRole("button", { name: "Choose what stays active" })).toBeInTheDocument();
    expect(notice).toHaveClass("border-grace/55", "bg-grace-soft");
  });

  it("is over My subscriptions too", async () => {
    serve();
    openSubscriptions();

    expect(await screen.findByRole("region", NOTICE)).toBeInTheDocument();
  });

  it("is not there while the plan is not in grace", async () => {
    serve(() => myPlan({ grace_until: null }));
    openAuthored();

    await screen.findByRole("table");
    expect(screen.queryByRole("region", { name: /plan/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Choose what stays active" })).not.toBeInTheDocument();
  });

  it("is never there for the admin, who has no limit, whatever else the plan says", async () => {
    serve(() => myPlan({ unlimited: true }));
    openAuthored();

    await screen.findByRole("table");
    expect(screen.queryByRole("region", { name: /plan/ })).not.toBeInTheDocument();
  });

  it("says in Spanish, in usted, the same things", async () => {
    await i18n.changeLanguage("es");
    serve();
    openAuthored();

    const notice = await screen.findByRole("region", { name: "Su plan Pro venció el 1 dic 2026. La gracia dura hasta el 8 dic 2026." });
    expect(notice).toHaveTextContent(
      "Hasta entonces todo sigue funcionando. Después, con Free siguen activas 2 estrategias propias y 2 suscripciones; hoy tiene 4 y 3. Elija cuáles; si no elige, siguen las más antiguas.",
    );
    expect(within(notice).getByRole("button", { name: "Elegir qué sigue activo" })).toBeInTheDocument();
  });

  it("changes its wording from a day before the grace ends: tomorrow, then today", async () => {
    vi.setSystemTime(new Date("2026-12-07T00:00:00Z"));
    serve();
    openAuthored();

    const tomorrow = await screen.findByRole("region", { name: "The grace of your Pro plan ends tomorrow, on Dec 8, 2026." });
    expect(tomorrow).toHaveTextContent(
      "After that, with Free 2 own strategies and 2 subscriptions stay active; today you have 4 and 3. If you do not choose, the oldest stay.",
    );
    expect(within(tomorrow).getByRole("button", { name: "Choose what stays active" })).toBeInTheDocument();
  });

  it("keeps the first wording until the day before the grace's last day starts, in UTC", async () => {
    vi.setSystemTime(new Date("2026-12-06T23:59:59Z"));
    serve();
    openAuthored();

    expect(
      await screen.findByRole("region", { name: "Your Pro plan expired on Dec 1, 2026. The grace lasts until Dec 8, 2026." }),
    ).toBeInTheDocument();
  });

  it("says the grace ends today on its last day", async () => {
    vi.setSystemTime(new Date("2026-12-08T10:00:00Z"));
    serve();
    openAuthored();

    expect(await screen.findByRole("region", { name: "The grace of your Pro plan ends today, on Dec 8, 2026." })).toBeInTheDocument();
  });

  it("says the last day in Spanish", async () => {
    await i18n.changeLanguage("es");
    vi.setSystemTime(new Date("2026-12-07T00:00:00Z"));
    serve();
    openAuthored();

    const notice = await screen.findByRole("region", { name: "La gracia de su plan Pro termina mañana, el 8 dic 2026." });
    expect(notice).toHaveTextContent(
      "Después, con Free siguen activas 2 estrategias propias y 2 suscripciones; hoy tiene 4 y 3. Si no elige, siguen las más antiguas.",
    );
  });

  it("speaks of a plan with one of each in the singular", async () => {
    serve(() => myPlan({ falls_back_to: { plan: "FREE", strategies: 1, subscriptions: 1 } }));
    openAuthored();

    expect(await screen.findByRole("region", NOTICE)).toHaveTextContent("with Free 1 own strategy and 1 subscription stay active");
  });
});

describe("the grey notice once the choice is made (PP.4, ex24)", () => {
  const chosen = () =>
    myPlan({
      choice_made: true,
      strategies: myPlan().strategies.map((row) => ({ ...row, kept: row.id === "s-mom" || row.id === "s-sol" })),
      subscriptions: myPlan().subscriptions.map((row) => ({ ...row, kept: row.id === "u-night" || row.id === "u-grid" })),
    });

  it("names what stays, says when the rest stops opening, and offers to change it", async () => {
    serve(chosen);
    openAuthored();

    const notice = await screen.findByRole("region", NOTICE);
    expect(notice).toHaveTextContent(
      "You chose what stays active with Free: Momentum 15m and SOL Trend 1h; Grid Hunter and Night Scalper. Whatever else stops opening positions on Dec 9, 2026.",
    );
    expect(notice).toHaveClass("bg-panel");
    expect(notice).not.toHaveClass("border-grace/55");
    expect(within(notice).queryByRole("button", { name: "Choose what stays active" })).not.toBeInTheDocument();
    expect(within(notice).getByRole("button", { name: "Change" })).toBeInTheDocument();
  });

  it("says it in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    serve(chosen);
    openAuthored();

    const notice = await screen.findByRole("region", { name: "Su plan Pro venció el 1 dic 2026. La gracia dura hasta el 8 dic 2026." });
    expect(notice).toHaveTextContent(
      "Eligió qué sigue activo con Free: Momentum 15m y SOL Trend 1h; Grid Hunter y Night Scalper. Lo demás deja de abrir posiciones el 9 dic 2026.",
    );
    expect(within(notice).getByRole("button", { name: "Cambiar" })).toBeInTheDocument();
  });

  it("opens the dialog marked as it was saved, not as the oldest", async () => {
    serve(chosen);
    openAuthored();

    fireEvent.click(await screen.findByRole("button", { name: "Change" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("checkbox", { name: /Momentum 15m/ })).toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: /SOL Trend 1h/ })).toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: /ETH Mean Reversion/ })).not.toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: /Night Scalper/ })).toBeChecked();
  });

  it("names a choice of nothing in a group by saying so", async () => {
    serve(() => myPlan({ choice_made: true, strategies: myPlan().strategies.map((row) => ({ ...row, kept: false })) }));
    openAuthored();

    expect(await screen.findByRole("region", NOTICE)).toHaveTextContent("nothing; Alpha and Grid Hunter");
  });
});

async function openDialog(plan: () => unknown = () => myPlan(), answer?: () => Response) {
  const served = serve(plan, answer);
  openAuthored();
  fireEvent.click(await screen.findByRole("button", { name: "Choose what stays active" }));
  const dialog = await screen.findByRole("dialog");
  return { served, dialog };
}

describe("the choice dialog (PP.4, ex24)", () => {
  it("names the plan it falls back to, says when things stop opening and that closes go on", async () => {
    const { dialog } = await openDialog();

    expect(dialog).toHaveAccessibleName("What stays active with Free");
    expect(dialog).toHaveTextContent(
      "From Dec 9, 2026, what you do not choose stops opening new positions; the ones already open close with their strategy, as always. You can change the choice until then.",
    );
    expect(dialog).toHaveTextContent("The oldest come checked: the ones that would stay if you choose nothing.");
  });

  it("lists both groups with how many are chosen of how many the plan allows", async () => {
    const { dialog } = await openDialog();

    const strategies = within(dialog).getByRole("group", { name: "My strategies" });
    const subscriptions = within(dialog).getByRole("group", { name: "My subscriptions" });
    expect(strategies).toHaveTextContent("2 of 2");
    expect(subscriptions).toHaveTextContent("2 of 2");
    expect(within(strategies).getAllByRole("checkbox")).toHaveLength(4);
    expect(within(subscriptions).getAllByRole("checkbox")).toHaveLength(3);
  });

  it("gives each row its since and its open positions, a subscription its author", async () => {
    const { dialog } = await openDialog();

    expect(within(dialog).getByRole("checkbox", { name: /ETH Mean Reversion/ }).closest("label")).toHaveTextContent(
      "ETH Mean Reversionsince Oct 21, 2026 · 1 open position",
    );
    expect(within(dialog).getByRole("checkbox", { name: /BTC Breakout 4h/ }).closest("label")).toHaveTextContent(
      "BTC Breakout 4hsince Nov 5, 2026",
    );
    expect(within(dialog).getByRole("checkbox", { name: /Grid Hunter/ }).closest("label")).toHaveTextContent(
      "Grid Hunter, by Lucassince Oct 18, 2026 · 1 open position",
    );
  });

  it("opens with the kept ones marked and the others dimmed, unreachable, saying why", async () => {
    const { dialog } = await openDialog();

    expect(within(dialog).getByRole("checkbox", { name: /ETH Mean Reversion/ })).toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: /BTC Breakout 4h/ })).toBeChecked();
    const momentum = within(dialog).getByRole("checkbox", { name: /Momentum 15m/ });
    expect(momentum).not.toBeChecked();
    expect(momentum).toBeDisabled();
    const row = momentum.closest("label");
    expect(row).toHaveClass("opacity-55");
    expect(row).toHaveAttribute("title", "You already chose 2 of 2. Uncheck another to choose this one.");
    expect(within(dialog).getByRole("checkbox", { name: /Night Scalper/ })).toBeDisabled();
  });

  it("frees the others as soon as one is unchecked, and counts what is left", async () => {
    const { dialog } = await openDialog();

    fireEvent.click(within(dialog).getByRole("checkbox", { name: /ETH Mean Reversion/ }));

    expect(within(dialog).getByRole("group", { name: "My strategies" })).toHaveTextContent("1 of 2");
    const momentum = within(dialog).getByRole("checkbox", { name: /Momentum 15m/ });
    expect(momentum).toBeEnabled();
    expect(momentum.closest("label")).not.toHaveClass("opacity-55");
    expect(momentum.closest("label")).not.toHaveAttribute("title");
    // The other group is its own limit: nothing moved there.
    expect(within(dialog).getByRole("checkbox", { name: /Night Scalper/ })).toBeDisabled();
  });

  it("sends nothing and closes on Cancel", async () => {
    const { dialog, served } = await openDialog();

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(served.puts).toEqual([]);
  });

  it("saves, untouched, what it opened with: the oldest, which changes nothing", async () => {
    const { dialog, served } = await openDialog();

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(served.puts).toEqual([{ strategies: ["s-eth", "s-btc"], subscriptions: ["u-alpha", "u-grid"] }]));
  });

  it("saves what was changed, then reads the plan and both lists again and closes", async () => {
    const { dialog, served } = await openDialog();
    const before = { ...served.gets };

    fireEvent.click(within(dialog).getByRole("checkbox", { name: /ETH Mean Reversion/ }));
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /SOL Trend 1h/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(served.puts).toEqual([{ strategies: ["s-btc", "s-sol"], subscriptions: ["u-alpha", "u-grid"] }]);
    await waitFor(() => expect(served.gets.plan).toBeGreaterThan(before.plan));
    await waitFor(() => expect(served.gets.strategies).toBeGreaterThan(before.strategies));
  });

  it("reads My subscriptions again after saving there", async () => {
    const served = serve();
    openSubscriptions();
    fireEvent.click(await screen.findByRole("button", { name: "Choose what stays active" }));
    const dialog = await screen.findByRole("dialog");
    const before = served.gets.held;

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(served.gets.held).toBeGreaterThan(before));
  });

  it("draws Save as an outline, as every green button is (L26)", async () => {
    const { dialog } = await openDialog();

    const save = within(dialog).getByRole("button", { name: "Save" });
    expect(save).toHaveClass("border-gain/45", "bg-transparent", "text-gain-bright");
    expect(save).not.toHaveClass("bg-gain");
  });

  it.each([
    [409, "NOT_IN_GRACE", "The grace has ended, so the choice can no longer be changed."],
    [422, "CHOICE_NOT_ACTIVE", "Something you chose is no longer active. Choose again."],
    [422, "CHOICE_OVER_THE_LIMIT", "You chose more than Free allows."],
    [500, "SOMETHING_ELSE", "The choice could not be saved. Try again."],
  ])("answers a %s %s in words and stays open", async (status, code, words) => {
    const { dialog } = await openDialog(() => myPlan(), () => jsonResponse({ detail: { error: code } }, status));

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(words);
    expect(screen.getByRole("dialog")).toBe(dialog);
  });

  it("says it all in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    const served = serve(
      () => myPlan(),
      () => jsonResponse({ detail: { error: "CHOICE_OVER_THE_LIMIT" } }, 422),
    );
    openAuthored();
    fireEvent.click(await screen.findByRole("button", { name: "Elegir qué sigue activo" }));
    const dialog = await screen.findByRole("dialog");

    expect(dialog).toHaveAccessibleName("Qué sigue activo con Free");
    expect(dialog).toHaveTextContent(
      "Desde el 9 dic 2026, lo que no elija deja de abrir posiciones nuevas; las que estén abiertas se cierran con su estrategia, como siempre. Puede cambiar la elección hasta entonces.",
    );
    expect(within(dialog).getByRole("group", { name: "Mis estrategias" })).toHaveTextContent("2 de 2");
    expect(within(dialog).getByRole("checkbox", { name: /ETH Mean Reversion/ }).closest("label")).toHaveTextContent(
      "desde 21 oct 2026 · 1 posición abierta",
    );
    expect(within(dialog).getByRole("checkbox", { name: /Grid Hunter/ }).closest("label")).toHaveTextContent("Grid Hunter, de Lucas");
    expect(within(dialog).getByRole("checkbox", { name: /Momentum 15m/ }).closest("label")).toHaveAttribute(
      "title",
      "Ya eligió 2 de 2. Destilde otra para elegir esta.",
    );
    expect(dialog).toHaveTextContent("Vienen marcadas las más antiguas, las que seguirían sin elegir.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Guardar" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Eligió más de lo que permite Free.");
    expect(served.puts).toHaveLength(1);
    expect(within(dialog).getByRole("button", { name: "Cancelar" })).toBeInTheDocument();
  });
});
