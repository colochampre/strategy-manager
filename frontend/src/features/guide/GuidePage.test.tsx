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
  "Add the coin of every pair to the key's Crypto list",
  "Put the account in Futures mode",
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
/** In the order of a payment (S9): the network, the address, the amount that arrives, a short one, the credit. */
const PAYMENT_TITLES_EN = [
  "Choose the network",
  "Copy the exact address",
  "Check what arrives",
  "If less arrives",
  "When it is credited",
];

describe("who sees which card", () => {
  it("shows an account with no strategy of its own the exchange recommendations, and not the author's", async () => {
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
  it("lists the ten of the exchange account, in order, then the two of the author, then the five of payments", async () => {
    serve([strategy()]);
    open();
    await authorReady();

    const titles = [...document.querySelectorAll("button[aria-expanded]")].map((button) => button.textContent ?? "");
    EXCHANGE_TITLES_EN.concat(AUTHOR_TITLES_EN, PAYMENT_TITLES_EN).forEach((title, index) => {
      expect(titles[index], title).toContain(title);
    });
    expect(titles).toHaveLength(17);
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
    const paymentFirst = screen.getByRole("button", { name: /^Choose the network/ });
    expect(first).toHaveAttribute("aria-expanded", "true");
    expect(second).toHaveAttribute("aria-expanded", "false");
    expect(authorFirst).toHaveAttribute("aria-expanded", "true");
    expect(authorSecond).toHaveAttribute("aria-expanded", "false");
    expect(paymentFirst).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByRole("button", { expanded: true })).toHaveLength(3);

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

    const tags = (title: RegExp) => within(screen.getByRole("button", { name: title })).queryAllByText(/^(Binance|Bybit|OKX|All|TradingView)$/).map((node) => node.textContent);
    expect(within(screen.getByRole("button", { name: /^Use a sub-account/ })).getByText("Recommended")).toBeInTheDocument();
    expect(tags(/^Use a sub-account/)).toEqual(["Binance", "Bybit", "OKX"]);
    expect(tags(/^No sub-account/)).toEqual(["Binance", "Bybit", "OKX"]);
    expect(tags(/^Two strategies/)).toEqual(["Binance", "Bybit", "OKX"]);
    expect(tags(/^Keep the account/)).toEqual(["Binance", "Bybit", "OKX"]);
    expect(tags(/^Use isolated margin/)).toEqual(["Bybit"]);
    expect(tags(/^Move what you deposit/)).toEqual(["Bybit"]);
    expect(tags(/^Add the coin of every pair/)).toEqual(["OKX"]);
    expect(tags(/^Put the account in Futures mode/)).toEqual(["OKX"]);
    expect(tags(/^A key that trades/)).toEqual(["All"]);
    expect(tags(/^TradingView alerts expire/)).toEqual(["TradingView"]);
    expect(tags(/^Widening the stop/)).toEqual(["All"]);
    expect(within(screen.getByRole("button", { name: /^No sub-account/ })).queryByText("Recommended")).not.toBeInTheDocument();
    expect(within(screen.getByRole("button", { name: /^Restrict the key/ })).queryByText("Recommended")).toBeInTheDocument();
    expect(within(screen.getByRole("button", { name: /^A key that trades/ })).queryByText("Recommended")).not.toBeInTheDocument();
  });

  it("says what an OKX account needs: the Crypto list that cannot be empty, and Futures mode in one-way", async () => {
    serve([]);
    open();

    await screen.findByRole("heading", { level: 2, name: "Your exchange account" });
    const crypto = bodyOf(/^Add the coin of every pair/);
    expect(crypto).toHaveTextContent(
      "On OKX the key has a Crypto list, and it can only trade the coins on it. Add the coin of every pair your strategies trade: SOL for SOLUSDT, for example.",
    );
    expect(crypto).toHaveTextContent("The list cannot be left empty. OKX refuses the orders of a coin that is not on it, even if the key can trade.");
    const mode = bodyOf(/^Put the account in Futures mode/);
    expect(mode).toHaveTextContent("The app trades OKX in Futures account mode and in one-way position mode (Net).");
    expect(mode).toHaveTextContent("It reads both before every opening and never changes them: if either is different, the opening is rejected.");
    expect(bodyOf(/^A key that trades/)).toHaveTextContent(
      "Link it with the passphrase you chose when you created the key. The app reads the key's permissions then.",
    );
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
      "Agregue la moneda de cada par a la lista Crypto de la clave",
      "Ponga la cuenta en modo Futures",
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

/** The body of the recommendation whose title starts with `title`, opened first. */
function bodyOf(title: RegExp): HTMLElement {
  const button = screen.getByRole("button", { name: title });
  if (button.getAttribute("aria-expanded") !== "true") fireEvent.click(button);
  return document.getElementById(button.getAttribute("aria-controls") ?? "") as HTMLElement;
}

describe("the payment guide (PP.6, S9)", () => {
  it("shows every user the payments card, an author or not, with its five entries in order", async () => {
    serve([]);
    open();

    expect(await screen.findByRole("heading", { level: 2, name: "Your payments" })).toBeInTheDocument();
    await answered();
    const titles = [...document.querySelectorAll("button[aria-expanded]")].map((button) => button.textContent ?? "");
    EXCHANGE_TITLES_EN.concat(PAYMENT_TITLES_EN).forEach((title, index) => {
      expect(titles[index], title).toContain(title);
    });
    expect(titles).toHaveLength(15);
  });

  it("tags the network entry with both networks, and the rest with every network", async () => {
    serve([]);
    open();

    const network = await screen.findByRole("button", { name: /^Choose the network/ });
    expect(within(network).queryAllByText(/^(TRON|BNB Chain|All)$/).map((node) => node.textContent)).toEqual(["TRON", "BNB Chain"]);
    const address = screen.getByRole("button", { name: /^Copy the exact address/ });
    expect(within(address).queryAllByText(/^(TRON|BNB Chain|All)$/).map((node) => node.textContent)).toEqual(["All"]);
  });

  it("explains the network, the exact address, the amount that arrives and a short payment", async () => {
    serve([]);
    open();
    await screen.findByRole("heading", { level: 2, name: "Your payments" });

    expect(bodyOf(/^Choose the network/)).toHaveTextContent(
      "You can pay on TRON (TRC20) or on BNB Chain (BEP20). Both are offered because which one is cheaper changes over time.",
    );
    const address = bodyOf(/^Copy the exact address/);
    expect(address).toHaveTextContent("Use the Copy the address button and paste it whole into your exchange.");
    expect(address).toHaveTextContent("Another network or another token (USDC, for example) does not arrive and cannot be recovered.");
    expect(bodyOf(/^Check what arrives/)).toHaveTextContent(
      "Before you confirm the withdrawal, your exchange shows how much arrives after its fee. That figure must be at least the amount the app shows.",
    );
    const short = bodyOf(/^If less arrives/);
    expect(short).toHaveTextContent("What arrives is credited to your balance all the same, and the purchase waits for what is missing.");
    expect(short).toHaveTextContent("If it is below your exchange's minimum withdrawal, send that minimum");
    expect(bodyOf(/^When it is credited/)).toHaveTextContent("There is no need to tell anyone or send a receipt");
  });

  it("scrolls to the payments card when the Guide opens at #payments, as the Payment guide button opens it", async () => {
    const scrolled = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled(this);
    };
    try {
      serve([]);
      renderAt(<GuidePage />, "/guide#payments");

      const heading = await screen.findByRole("heading", { level: 2, name: "Your payments" });
      expect(heading).toHaveAttribute("id", "payments");
      await waitFor(() => expect(scrolled).toHaveBeenCalledWith(heading));
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it("does not scroll when the Guide opens with no hash", async () => {
    const scrolled = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scrolled;
    try {
      serve([]);
      open();
      await screen.findByRole("heading", { level: 2, name: "Your payments" });
      await answered();

      expect(scrolled).not.toHaveBeenCalled();
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it("tells it in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    serve([]);
    open();

    expect(await screen.findByRole("heading", { level: 2, name: "Sus pagos" })).toBeInTheDocument();
    for (const title of ["Elija la red", "Copie la dirección exacta", "Revise lo que llega", "Si llega menos", "Cuándo se acredita"]) {
      expect(screen.getByRole("button", { name: new RegExp(`^${title}`) })).toBeInTheDocument();
    }
    expect(bodyOf(/^Copie la dirección exacta/)).toHaveTextContent(
      "Use el botón Copiar la dirección y péguela completa en su exchange.",
    );
    expect(bodyOf(/^Si llega menos/)).toHaveTextContent(
      "Lo que llega se acredita igual a su saldo, y la compra queda esperando lo que falta.",
    );
  });
});
