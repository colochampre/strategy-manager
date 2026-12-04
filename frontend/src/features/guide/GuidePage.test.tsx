import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GuidePage } from "@/features/guide/GuidePage";
import i18n from "@/shared/i18n";
import { jsonResponse, lock, renderAt, stubApi, unlock } from "@/test/harness";

function strategy(overrides: Record<string, unknown> = {}) {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    name: "Trend Rider 4h",
    exchange: "bybit",
    venue: "usdt-m",
    settlement_currency: "USDT",
    fill_mode: "SKIP",
    subscription: null,
    enabled: true,
    archived_at: null,
    allowed_pairs: ["SOLUSDT"],
    uptime: { seconds: 60, first_enabled_at: "2026-09-18T10:00:00Z", baseline: false },
    created_at: "2026-09-01T10:00:00Z",
    visibility: "PRIVATE",
    share_token: null,
    secret_last4: "x4F2",
    description: null,
    subscribers: 0,
    live_subscribers: 0,
    capital: null,
    stop_loss_pct: "10.00",
    tv_alert_expires_on: null,
    ...overrides,
  };
}

/** The API with these strategies as the author's list. */
function serve(rows: unknown[]) {
  stubApi({ kind: "ok", body: {} }, [], { kind: "ok", body: [] }, {}, (url, init) => {
    if (/\/api\/strategies(\?|$)/.test(url) && (init?.method ?? "GET") === "GET") return Promise.resolve(jsonResponse(rows));
    return undefined;
  });
}

function open() {
  renderAt(<GuidePage />, "/guide");
}

/** An author's page is whole once the "Your strategies" card is drawn. */
async function authorReady(): Promise<HTMLElement> {
  return await screen.findByRole("heading", { level: 2, name: /Your strategies|Sus estrategias/ });
}

/** The strategies list was asked for and its answer had time to be drawn: what is absent now is absent for good. */
async function answered() {
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => /\/api\/strategies/.test(String(url)))).toBe(true));
  await new Promise((resolve) => setTimeout(resolve, 30));
}

beforeEach(unlock);
afterEach(async () => {
  vi.unstubAllGlobals();
  lock();
  await i18n.changeLanguage("en");
});

/** In the order the user acts on them: the setup first, as it is done, then the rules for trading. */
const EXCHANGE_TITLES_EN = [
  "Use a sub-account for the app",
  "A key that trades and does not withdraw",
  "Restrict the key to the server's IP",
  "Keep the account in one-way mode",
  "Use isolated margin across the account",
  "Move what you deposit to the Unified Account",
  "Two strategies on the same pair do not trade at once",
  "No sub-account: do not trade by hand the pairs of your open strategies",
];
const AUTHOR_TITLES_EN = [
  "TradingView alerts expire",
  "Widening the stop lowers your subscribers' leverage",
];

describe("who sees which card", () => {
  it("shows an account with no strategy of its own only the exchange recommendations", async () => {
    serve([]);
    open();

    expect(await screen.findByRole("heading", { level: 2, name: "Your exchange account" })).toBeInTheDocument();
    await answered();
    expect(screen.queryByRole("heading", { level: 2, name: "Your strategies" })).not.toBeInTheDocument();
  });

  it("shows an author the strategies card, and no Reminders card (L18: the date lives in the table and the webhook panel)", async () => {
    serve([strategy({ tv_alert_expires_on: "2026-12-05" })]);
    open();

    await authorReady();
    expect(screen.getByRole("heading", { level: 2, name: "Your exchange account" })).toBeInTheDocument();
    await answered();
    expect(screen.queryByRole("heading", { level: 2, name: "Reminders" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Reminders" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Update date|Load date/ })).not.toBeInTheDocument();
    expect(document.querySelector("input[type='date']")).toBeNull();
    // No strategy is listed by name: the Guide holds recommendations only.
    expect(screen.queryByText("Trend Rider 4h")).not.toBeInTheDocument();
  });

  it("does not count an archived strategy as one of the author's", async () => {
    serve([strategy({ archived_at: "2026-11-01T10:00:00Z" })]);
    open();

    expect(await screen.findByRole("heading", { level: 2, name: "Your exchange account" })).toBeInTheDocument();
    await answered();
    expect(screen.queryByRole("heading", { level: 2, name: "Your strategies" })).not.toBeInTheDocument();
  });

  it("opens with the page header: Guide and its subtitle", async () => {
    serve([]);
    open();

    expect(await screen.findByRole("heading", { level: 1, name: "Guide" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("Guide");
    // The Reminders card left the Guide (L18), so the subtitle no longer promises reminders (owner, L19).
    expect(screen.queryByText("Recommendations for using the app without surprises.")).toBeInTheDocument();
  });
});

describe("the recommendations", () => {
  it("lists the eight of the exchange account, in order, then the two of the author", async () => {
    serve([strategy()]);
    open();
    await authorReady();

    const titles = [...document.querySelectorAll("button[aria-expanded]")].map((button) => button.textContent ?? "");
    EXCHANGE_TITLES_EN.concat(AUTHOR_TITLES_EN).forEach((title, index) => {
      expect(titles[index], title).toContain(title);
    });
    expect(titles).toHaveLength(10);
  });

  it("gives the IP to restrict the key to, the server's, for every exchange, and says a Bybit key without it expires", async () => {
    serve([]);
    open();

    const ip = await screen.findByRole("button", { name: /^Restrict the key to the server's IP/ });
    expect(within(ip).queryAllByText(/^(Binance|Bybit|All)$/).map((node) => node.textContent)).toEqual(["All"]);
    fireEvent.click(ip);
    const body = document.getElementById(ip.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(body).toHaveTextContent(
      "When you create the key, allow only the IP 159.195.148.136: it is the app's server, which sends every read and every order of yours. With any other IP, your own included, the exchange refuses them.",
    );
    expect(body).toHaveTextContent("A key without an IP restriction expires after 3 months.");
  });

  it("opens only the first of each card, and toggles on a click", async () => {
    serve([strategy()]);
    open();
    await authorReady();

    const first = screen.getByRole("button", { name: /^Use a sub-account for the app/ });
    const second = screen.getByRole("button", { name: /^No sub-account/ });
    const authorFirst = screen.getByRole("button", { name: /^TradingView alerts expire/ });
    const authorSecond = screen.getByRole("button", { name: /^Widening the stop/ });
    expect(first).toHaveAttribute("aria-expanded", "true");
    expect(second).toHaveAttribute("aria-expanded", "false");
    expect(authorFirst).toHaveAttribute("aria-expanded", "true");
    expect(authorSecond).toHaveAttribute("aria-expanded", "false");
    expect(screen.getAllByRole("button", { expanded: true })).toHaveLength(2);

    fireEvent.click(second);
    expect(second).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Before trading by hand, check in My trades which pairs have open positions\./)).toBeInTheDocument();

    fireEvent.click(first);
    expect(first).toHaveAttribute("aria-expanded", "false");
  });

  it("marks the sub-account Recommended and names the exchange each one applies to", async () => {
    serve([strategy()]);
    open();
    await authorReady();

    const tags = (title: RegExp) => within(screen.getByRole("button", { name: title })).queryAllByText(/^(Binance|Bybit|All|TradingView)$/).map((node) => node.textContent);
    expect(within(screen.getByRole("button", { name: /^Use a sub-account/ })).getByText("Recommended")).toBeInTheDocument();
    expect(tags(/^Use a sub-account/)).toEqual(["Binance", "Bybit"]);
    expect(tags(/^No sub-account/)).toEqual(["Binance", "Bybit"]);
    expect(tags(/^Two strategies/)).toEqual(["Binance", "Bybit"]);
    expect(tags(/^Keep the account/)).toEqual(["Binance", "Bybit"]);
    expect(tags(/^Use isolated margin/)).toEqual(["Bybit"]);
    expect(tags(/^Move what you deposit/)).toEqual(["Bybit"]);
    expect(tags(/^A key that trades/)).toEqual(["All"]);
    expect(tags(/^TradingView alerts expire/)).toEqual(["TradingView"]);
    expect(tags(/^Widening the stop/)).toEqual(["All"]);
    expect(within(screen.getByRole("button", { name: /^No sub-account/ })).queryByText("Recommended")).not.toBeInTheDocument();
    expect(within(screen.getByRole("button", { name: /^Restrict the key/ })).queryByText("Recommended")).toBeInTheDocument();
    expect(within(screen.getByRole("button", { name: /^A key that trades/ })).queryByText("Recommended")).not.toBeInTheDocument();
  });

  it("gives the sub-account its per-exchange notes", async () => {
    serve([]);
    open();

    const first = await screen.findByRole("button", { name: /^Use a sub-account/ });
    const body = document.getElementById(first.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(body).toHaveTextContent("An ordinary user can have up to 5 sub-accounts.");
    expect(body).toHaveTextContent("You can transfer between the main account and the sub-account in both directions.");
  });

  it("says where the alert's date is set: the Expiry column of My strategies, or the alert's panel on the strategy's page", async () => {
    serve([strategy()]);
    open();
    await authorReady();

    const alerts = screen.getByRole("button", { name: /^TradingView alerts expire/ });
    const body = document.getElementById(alerts.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(body).toHaveTextContent(
      "With Premium or Ultimate you can choose \"No expiration\". Otherwise, enter the date of each alert in the Expiry column of My strategies, or in Connect a TradingView alert, on the strategy's page.",
    );
    expect(body).not.toHaveTextContent("Reminders");
  });

  it("tells it in Spanish, in usted, with the approved titles and tags", async () => {
    await i18n.changeLanguage("es");
    serve([strategy()]);
    open();

    expect(await screen.findByRole("heading", { level: 2, name: "Sus estrategias" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 2, name: "Recordatorios" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Guía" })).toBeInTheDocument();
    expect(screen.queryByText("Recomendaciones para operar con la app sin sorpresas.")).toBeInTheDocument();
    for (const title of [
      "Use una subcuenta para la app",
      "Sin subcuenta: no opere a mano los pares de sus estrategias abiertas",
      "Dos estrategias en el mismo par no operan a la vez",
      "Mantenga la cuenta en modo unidireccional",
      "Use margen aislado en toda la cuenta",
      "Pase a la Cuenta Unificada lo que deposite",
      "Una clave que opere y que no retire",
      "Restrinja la clave a la IP del servidor",
      "Las alertas de TradingView vencen",
      "Ampliar el stop baja el apalancamiento de sus suscriptores",
    ]) {
      expect(screen.getByRole("button", { name: new RegExp(`^${title}`) })).toBeInTheDocument();
    }
    const first = screen.getByRole("button", { name: /^Use una subcuenta/ });
    expect(within(first).getByText("Recomendado")).toBeInTheDocument();
    expect(within(screen.getByRole("button", { name: /^Una clave que opere/ })).getByText("Todos")).toBeInTheDocument();
    const body = document.getElementById(first.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(body).toHaveTextContent("Una subcuenta tiene su propio saldo y sus propias claves.");

    const alerts = screen.getByRole("button", { name: /^Las alertas de TradingView vencen/ });
    expect(document.getElementById(alerts.getAttribute("aria-controls") ?? "")).toHaveTextContent(
      "Si no, cargue la fecha de cada alerta en la columna Vencimiento de Mis estrategias, o en Conectar una alerta de TradingView, en la página de la estrategia.",
    );
  });
});
