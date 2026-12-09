import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import i18n from "@/shared/i18n";
import { billingBody, jsonResponse, myPlan, renderAt, resetExchangeScope, stubApi, unlock } from "@/test/harness";

/** Dec 3, 2026, UTC, noon: the day of ex25, with María's Pro running until Dec 15. Only `Date` is faked. */
const NOW = new Date("2026-12-03T12:00:00Z");
const TRON_ADDRESS = "TPm8bK3vQx7RfYs2Lw9NcJd4HzUe6Ga1Wt";
const BSC_ADDRESS = "0x71C7656EC7ab88b098defB751B7401B5f6d8976F";

type State = { billing: Record<string, unknown>; plan: Record<string, unknown> };
type Handler = (body: Record<string, unknown> | null, state: State) => Response;

interface Sent {
  method: string;
  path: string;
  body: unknown;
}

/** María's plan: Pro until Dec 15 with 4 own strategies and 3 subscriptions active, no grace. */
function pro(overrides: Record<string, unknown> = {}) {
  return myPlan({
    plan: "PRO",
    plan_until: "2026-12-15T23:59:59Z",
    grace_until: null,
    falls_back_to: null,
    active: { strategies: 4, subscriptions: 3 },
    strategies: [],
    subscriptions: [],
    ...overrides,
  });
}

/**
 * The API of the Plan view. The billing and the plan answer what `state` holds, and a write is answered by its handler
 * (a 204 when a test names none), which may change `state` as the server would. `sent` lists every write.
 */
function serve(initial: { billing?: Record<string, unknown>; plan?: Record<string, unknown> } = {}, handlers: Record<string, Handler> = {}) {
  const state: State = { billing: initial.billing ?? billingBody(), plan: initial.plan ?? pro() };
  const sent: Sent[] = [];
  stubApi({ kind: "ok", body: {} }, [], { kind: "ok", body: [] }, {}, (url, init) => {
    const billing = /\/api\/me\/billing(\/[a-z-]+)?$/.exec(url);
    const method = init?.method ?? "GET";
    if (billing !== null) {
      if (method === "GET") return Promise.resolve(jsonResponse(state.billing));
      const body = init?.body === undefined ? null : (JSON.parse(String(init.body)) as Record<string, unknown>);
      const path = `/api/me/billing${billing[1] ?? ""}`;
      sent.push({ method, path, body });
      const handler = handlers[`${method} ${billing[1] ?? ""}`];
      return Promise.resolve(handler === undefined ? jsonResponse(null, 204) : handler(body, state));
    }
    if (url.endsWith("/api/me/plan") && method === "GET") return Promise.resolve(jsonResponse(state.plan));
    return undefined;
  });
  return { state, sent };
}

function open() {
  renderAt(<AppRoutes />, "/settings/plan");
}

function card(name: string | RegExp) {
  return screen.getByRole("region", { name });
}

function entry(overrides: Record<string, unknown>) {
  return {
    kind: "PAYMENT",
    amount: "10",
    balance_after: "10",
    plan: null,
    period: null,
    plan_until_after: null,
    network: "TRON",
    tx_id: "a91f0cdeadbeefe83c07",
    created_at: "2026-11-14T10:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  unlock();
  resetExchangeScope();
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
});

afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await act(() => i18n.changeLanguage("en"));
});

describe("Your plan", () => {
  it("shows the plan, its price, its date and how much of its limits is active, with a balance that is not refunded", async () => {
    serve();
    open();

    const summary = await screen.findByRole("region", { name: "Your plan" });
    expect(within(summary).getByText("10.00 USDT per month")).toBeInTheDocument();
    expect(within(summary).getByText("Dec 15, 2026")).toBeInTheDocument();
    expect(within(summary).getByText("in 12 days")).toBeInTheDocument();
    expect(within(summary).getByText("4 of 10 · 3 of 10")).toBeInTheDocument();
    expect(within(summary).getByText("0.00")).toBeInTheDocument();
    expect(within(summary).getByText("not refunded")).toBeInTheDocument();
  });

  it("takes the limits from the server, so a changed setting is what the screen says", async () => {
    serve({
      billing: billingBody({
        limits: {
          FREE: { strategies: 2, subscriptions: 2 },
          PRO: { strategies: 12, subscriptions: 7 },
          PREMIUM: { strategies: 25, subscriptions: 25 },
        },
      }),
    });
    open();

    expect(await screen.findByText("4 of 12 · 3 of 7")).toBeInTheDocument();
    expect(within(card("Plans")).getByText("12 own strategies active")).toBeInTheDocument();
  });

  it("says when a plan has run out and the grace is on", async () => {
    serve({ plan: pro({ plan_until: "2026-12-01T23:59:59Z", grace_until: "2026-12-08T23:59:59Z" }) });
    open();

    const summary = await screen.findByRole("region", { name: "Your plan" });
    expect(within(summary).getByText("Dec 1, 2026")).toBeInTheDocument();
    expect(within(summary).getByText("expired; the grace lasts until Dec 8, 2026")).toBeInTheDocument();
  });

  it("has no renewal and no end date on Free", async () => {
    serve({ plan: pro({ plan: "FREE", plan_until: null, active: { strategies: 1, subscriptions: 0 } }) });
    open();

    const summary = await screen.findByRole("region", { name: "Your plan" });
    expect(within(summary).getByText("1 of 2 · 0 of 2")).toBeInTheDocument();
    expect(within(summary).getByText("no expiry")).toBeInTheDocument();
    expect(within(summary).queryByRole("switch")).not.toBeInTheDocument();
  });

  it("says there is no limit for an administrator, who has nothing to buy", async () => {
    serve({ plan: pro({ plan: "FREE", plan_until: null, unlimited: true }) });
    open();

    const summary = await screen.findByRole("region", { name: "Your plan" });
    expect(within(summary).getAllByText("No limit").length).toBeGreaterThan(0);
    expect(screen.queryByRole("region", { name: "Plans" })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Payment history" })).toBeInTheDocument();
  });

  it("says that it could not read the plan when the server fails", async () => {
    stubApi({ kind: "ok", body: {} }, [], { kind: "ok", body: [] }, {}, (url) =>
      url.endsWith("/api/me/billing") ? Promise.resolve(jsonResponse({ detail: "down" }, 500)) : undefined,
    );
    open();

    expect(await screen.findByRole("alert")).toHaveTextContent("Your plan could not be read.");
  });
});

describe("the renewal from the balance", () => {
  const saved: Handler = (body, state) => {
    state.billing = { ...state.billing, auto_renew: body?.auto_renew, renewal_period: body?.period, renewal_plan: body?.renewal_plan };
    return jsonResponse(null, 204);
  };

  it("is off by default, with its period dimmed, and turning it on saves the three settings and reads them back", async () => {
    const { sent } = serve({}, { "PUT /renewal": saved });
    open();

    const toggle = await screen.findByRole("switch", { name: "Automatic renewal" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    const period = screen.getByRole("radiogroup", { name: "Renewal period" });
    expect(within(period).getByRole("radio", { name: "Monthly", checked: true })).toBeDisabled();
    expect(within(period).getByRole("radio", { name: "Yearly" })).toBeDisabled();

    fireEvent.click(toggle);

    await waitFor(() => expect(screen.getByRole("switch", { name: "Automatic renewal" })).toHaveAttribute("aria-checked", "true"));
    expect(sent).toEqual([
      { method: "PUT", path: "/api/me/billing/renewal", body: { auto_renew: true, period: "MONTH", renewal_plan: null } },
    ]);
    expect(within(screen.getByRole("radiogroup", { name: "Renewal period" })).getByRole("radio", { name: "Yearly" })).toBeEnabled();
  });

  it("keeps the renewal on and the plan it buys when the period changes to a year", async () => {
    const { sent } = serve(
      { billing: billingBody({ auto_renew: true, renewal_plan: "PRO" }), plan: pro({ plan: "PREMIUM" }) },
      { "PUT /renewal": saved },
    );
    open();

    fireEvent.click(within(await screen.findByRole("radiogroup", { name: "Renewal period" })).getByRole("radio", { name: "Yearly" }));

    await waitFor(() => expect(within(screen.getByRole("radiogroup", { name: "Renewal period" })).getByRole("radio", { name: "Yearly", checked: true })).toBeInTheDocument());
    expect(sent).toEqual([
      { method: "PUT", path: "/api/me/billing/renewal", body: { auto_renew: true, period: "YEAR", renewal_plan: "PRO" } },
    ]);
  });

  it("says what is debited and when, and that the balance covers it", async () => {
    serve({ billing: billingBody({ auto_renew: true, balance: "120" }) });
    open();

    expect(await screen.findByText("On Dec 15, 2026, 10.00 USDT are debited from your balance for 1 month of Pro.")).toBeInTheDocument();
    expect(screen.getByText("Your balance of 120.00 USDT covers 1 month of Pro (10.00 USDT).")).toBeInTheDocument();
  });

  it("warns when the balance does not cover the period chosen, and nothing is debited then", async () => {
    serve({ billing: billingBody({ auto_renew: true, renewal_period: "YEAR", balance: "40" }) });
    open();

    expect(
      await screen.findByText(
        "Your balance of 40.00 USDT does not cover 1 year of Pro (100.00 USDT). If you do not deposit what is missing before Dec 15, 2026, nothing is debited and the grace begins.",
      ),
    ).toBeInTheDocument();
  });

  it("words a refusal under the row", async () => {
    serve({}, { "PUT /renewal": () => jsonResponse({ detail: { error: "MOVE_UP_APPLIES_AT_ONCE" } }, 409) });
    open();

    fireEvent.click(await screen.findByRole("switch", { name: "Automatic renewal" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Moving up applies at once and is done with Move up, not with the renewal.");
  });

  it("says a lower plan is what the renewal buys after a move down", async () => {
    serve({ billing: billingBody({ auto_renew: true, renewal_plan: "PRO" }), plan: pro({ plan: "PREMIUM" }) });
    open();

    expect(await screen.findByText(/From then on, the renewal buys Pro\./)).toBeInTheDocument();
  });
});

describe("the pending payment", () => {
  const armed = { plan: "PRO", period: "YEAR", price: "100", missing: "100" };
  const assign: Handler = (body, state) => {
    const network = String(body?.network);
    const address = network === "TRON" ? TRON_ADDRESS : BSC_ADDRESS;
    state.billing = { ...state.billing, deposit_addresses: [...(state.billing.deposit_addresses as unknown[]), { network, address }] };
    return jsonResponse({ network, address });
  };

  it("asks for the user's own address on TRON the first time and shows it with the amount missing", async () => {
    const { sent } = serve({ billing: billingBody({ armed }) }, { "POST /deposit-address": assign });
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    await waitFor(() => expect(within(pending).getByTestId("deposit-address")).toHaveTextContent(TRON_ADDRESS));
    expect(sent).toEqual([{ method: "POST", path: "/api/me/billing/deposit-address", body: { network: "TRON" } }]);
    expect(within(pending).getByTestId("pending-amount")).toHaveTextContent("100.00");
    expect(within(pending).getByText("1 year of Pro: 100.00 · your balance: 0.00 · missing: 100.00")).toBeInTheDocument();
    expect(within(pending).getByText("Waiting for the transfer")).toBeInTheDocument();
    expect(within(pending).getByText("Your deposit address on TRON")).toBeInTheDocument();
  });

  it("sends the amount missing, not the price, when the balance already holds part of it", async () => {
    serve({ billing: billingBody({ balance: "40", armed: { ...armed, missing: "60" } }) }, { "POST /deposit-address": assign });
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    expect(within(pending).getByTestId("pending-amount")).toHaveTextContent("60.00");
    expect(within(pending).getByText("1 year of Pro: 100.00 · your balance: 40.00 · missing: 60.00")).toBeInTheDocument();
  });

  it("rounds what is missing up to the next cent, so sending the amount shown covers the purchase", async () => {
    // A short payment can leave a balance with more than two decimals (TRON USDT has six).
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    serve({
      billing: billingBody({
        balance: "95.126",
        armed: { ...armed, missing: "4.874" },
        deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }],
      }),
    });
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    expect(within(pending).getByTestId("pending-amount")).toHaveTextContent("4.88");
    expect(within(pending).getByText(/missing: 4\.88$/)).toBeInTheDocument();
    fireEvent.click(within(pending).getByRole("button", { name: "Copy the amount" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("4.88"));
  });

  it("asks for one cent when less than a cent is missing, never for nothing", async () => {
    serve({
      billing: billingBody({
        balance: "99.9987",
        armed: { ...armed, missing: "0.0013" },
        deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }],
      }),
    });
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    expect(within(pending).getByTestId("pending-amount")).toHaveTextContent("0.01");
  });

  it("does not ask again for an address it already has, and asks for the other network's when it is chosen", async () => {
    const { sent } = serve(
      { billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) },
      { "POST /deposit-address": assign },
    );
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    expect(within(pending).getByTestId("deposit-address")).toHaveTextContent(TRON_ADDRESS);
    expect(sent).toEqual([]);

    fireEvent.click(within(pending).getByRole("radio", { name: "BNB Chain (BEP20)" }));

    await waitFor(() => expect(within(pending).getByTestId("deposit-address")).toHaveTextContent(BSC_ADDRESS));
    expect(sent).toEqual([{ method: "POST", path: "/api/me/billing/deposit-address", body: { network: "BSC" } }]);
    expect(within(pending).getByText("Your deposit address on BNB Chain")).toBeInTheDocument();
  });

  it("says a network is not available when the server does not offer it", async () => {
    serve(
      { billing: billingBody({ armed }) },
      { "POST /deposit-address": () => jsonResponse({ detail: { error: "NETWORK_NOT_CONFIGURED" } }, 409) },
    );
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    expect(await within(pending).findByRole("alert")).toHaveTextContent("This network is not available now. Choose the other one.");
  });

  it("links the payment guide, opening the Guide on its payments card, beside cancelling (D25)", async () => {
    serve({ billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) });
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    const guide = within(pending).getByRole("link", { name: "Payment guide" });
    expect(guide).toHaveAttribute("href", "/guide#payments");
    const cancel = within(pending).getByRole("button", { name: "Cancel the purchase" });
    expect(guide.compareDocumentPosition(cancel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("names the payment guide in Spanish", async () => {
    await act(() => i18n.changeLanguage("es"));
    serve({ billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) });
    open();

    expect(await screen.findByRole("link", { name: "Guía de pago" })).toHaveAttribute("href", "/guide#payments");
  });

  it("copies the address and the amount as the exchange takes them", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    serve({ billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) });
    open();

    const pending = await screen.findByRole("region", { name: "Pending payment: 1 year of Pro" });
    fireEvent.click(within(pending).getByRole("button", { name: "Copy the address" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(TRON_ADDRESS));
    fireEvent.click(within(pending).getByRole("button", { name: "Copy the amount" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("100.00"));
  });

  it("says from when the plan is extended, per D20: from its date while the same plan runs", async () => {
    serve({ billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) });
    open();

    expect(
      await screen.findByText("Once it arrives, your Pro plan is extended by a year from Dec 15, 2026: until Dec 15, 2027."),
    ).toBeInTheDocument();
  });

  it("extends from the old date during the grace, so paying late gains nothing", async () => {
    serve({
      billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }),
      plan: pro({ plan_until: "2026-12-01T23:59:59Z", grace_until: "2026-12-08T23:59:59Z" }),
    });
    open();

    expect(
      await screen.findByText("Once it arrives, your Pro plan is extended by a year from Dec 1, 2026: until Dec 1, 2027."),
    ).toBeInTheDocument();
  });

  it("starts today when no plan is in force", async () => {
    serve({
      billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }),
      plan: pro({ plan: "FREE", plan_until: null }),
    });
    open();

    expect(await screen.findByText("Once it arrives, your Pro plan starts today and runs for a year: until Dec 3, 2027.")).toBeInTheDocument();
  });

  it("extends a higher plan from the date the move up gives while a lower one runs", async () => {
    serve({
      billing: billingBody({
        armed: { plan: "PREMIUM", period: "MONTH", price: "20", missing: "20" },
        move_up: { plan: "PREMIUM", until: "2026-12-09T23:59:59Z" },
        deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }],
      }),
    });
    open();

    expect(
      await screen.findByText("Once it arrives, your Premium plan is extended by a month from Dec 9, 2026: until Jan 9, 2027."),
    ).toBeInTheDocument();
  });

  it("cancels the purchase with a DELETE and the card goes", async () => {
    const { sent } = serve(
      { billing: billingBody({ armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) },
      {
        "DELETE /purchase": (_body, state) => {
          state.billing = { ...state.billing, armed: null };
          return jsonResponse(null, 204);
        },
      },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Cancel the purchase" }));

    await waitFor(() => expect(screen.queryByRole("region", { name: /Pending payment/ })).not.toBeInTheDocument());
    expect(sent).toEqual([{ method: "DELETE", path: "/api/me/billing/purchase", body: null }]);
  });

  it("draws no pending payment, and offers no payment guide, when nothing is armed", async () => {
    serve();
    open();

    await screen.findByRole("region", { name: "Plans" });
    expect(screen.queryByRole("region", { name: /Pending payment/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /guide/i })).not.toBeInTheDocument();
  });

});

describe("the plans", () => {
  const armedAnswer: Handler = (body, state) => {
    state.billing = { ...state.billing, armed: { plan: body?.plan, period: body?.period, price: "10", missing: "10" } };
    return jsonResponse({ bought: false, missing: "10" });
  };

  it("lists Free, Pro and Premium with their prices and limits, and marks the one in force", async () => {
    serve();
    open();

    const plans = await screen.findByRole("region", { name: "Plans" });
    expect(within(plans).getByText("or 100 per year: two months free")).toBeInTheDocument();
    expect(within(plans).getByText("or 200 per year: two months free")).toBeInTheDocument();
    expect(within(plans).getByText("25 own strategies active")).toBeInTheDocument();
    expect(within(plans).getAllByText("Your plan")).toHaveLength(1);
    expect(within(plans).getByText("Your plan becomes Free if you do not renew it.")).toBeInTheDocument();
  });

  it("pays a month of the plan in force with a POST of the plan and period", async () => {
    const { sent } = serve({}, { "POST /purchase": armedAnswer });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({ method: "POST", path: "/api/me/billing/purchase", body: { plan: "PRO", period: "MONTH" } });
    expect(await screen.findByRole("region", { name: "Pending payment: 1 month of Pro" })).toBeInTheDocument();
  });

  it("pays a year when the Yearly period is chosen, and shows the yearly prices", async () => {
    const { sent } = serve({}, { "POST /purchase": armedAnswer });
    open();

    const plans = await screen.findByRole("region", { name: "Plans" });
    fireEvent.click(within(plans).getByRole("radio", { name: "Yearly" }));
    expect(within(plans).getByText("or 10 per month")).toBeInTheDocument();
    fireEvent.click(within(plans).getByRole("button", { name: "Pay 1 year" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]?.body).toEqual({ plan: "PRO", period: "YEAR" });
  });

  it("buys at once when the balance covers it: no pending payment is left and the plan is read again", async () => {
    const { sent } = serve(
      { billing: billingBody({ balance: "25" }) },
      {
        "POST /purchase": (_body, state) => {
          state.billing = { ...state.billing, balance: "15", last_purchase_period: "MONTH" };
          state.plan = pro({ plan_until: "2027-01-15T23:59:59Z" });
          return jsonResponse({ bought: true, missing: "0" });
        },
      },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));

    expect(await screen.findByText("Jan 15, 2027")).toBeInTheDocument();
    expect(sent).toHaveLength(1);
    expect(screen.queryByRole("region", { name: /Pending payment/ })).not.toBeInTheDocument();
  });

  it("offers every paid plan to someone on Free", async () => {
    serve({ plan: pro({ plan: "FREE", plan_until: null }) });
    open();

    const plans = await screen.findByRole("region", { name: "Plans" });
    expect(within(plans).getAllByRole("button", { name: "Pay 1 month" })).toHaveLength(2);
    expect(within(plans).queryByRole("button", { name: /Move/ })).not.toBeInTheDocument();
  });

  it("offers any plan to pay for during the grace, since no plan is running", async () => {
    serve({ plan: pro({ plan_until: "2026-12-01T23:59:59Z", grace_until: "2026-12-08T23:59:59Z" }) });
    open();

    const plans = await screen.findByRole("region", { name: "Plans" });
    expect(within(plans).getAllByRole("button", { name: "Pay 1 month" })).toHaveLength(2);
  });

  it("words a refusal of the purchase under the plans", async () => {
    serve({}, { "POST /purchase": () => jsonResponse({ detail: { error: "DOWNGRADE_APPLIES_AT_PERIOD_END" } }, 409) });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A lower plan applies at the end of the period you paid for: choose it with Move down.",
    );
  });
});

describe("paying again right after a purchase (PP.5a)", () => {
  const recent = entry({
    kind: "PURCHASE",
    amount: "-10",
    balance_after: "0",
    plan: "PRO",
    period: "MONTH",
    network: null,
    tx_id: null,
    plan_until_after: "2026-12-15T23:59:59Z",
    created_at: "2026-12-03T11:58:00Z",
  });

  it("asks before arming another purchase, and arms nothing when it is cancelled", async () => {
    const { sent } = serve({ billing: billingBody({ entries: [recent], last_purchase_period: "MONTH" }) });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));

    const dialog = await screen.findByRole("dialog", { name: "You just bought a plan" });
    expect(dialog).toHaveTextContent("Your last purchase, 1 month of Pro, was a moment ago.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(sent).toEqual([]);
  });

  it("arms the purchase when the user pays anyway", async () => {
    const { sent } = serve(
      { billing: billingBody({ entries: [recent], last_purchase_period: "MONTH" }) },
      { "POST /purchase": () => jsonResponse({ bought: false, missing: "10" }) },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Pay anyway" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({ method: "POST", path: "/api/me/billing/purchase", body: { plan: "PRO", period: "MONTH" } });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("does not ask when the last purchase is not recent", async () => {
    const { sent } = serve(
      { billing: billingBody({ entries: [{ ...recent, created_at: "2026-12-03T11:30:00Z" }] }) },
      { "POST /purchase": () => jsonResponse({ bought: false, missing: "10" }) },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("does not ask for a payment that merely arrived", async () => {
    const { sent } = serve(
      { billing: billingBody({ entries: [entry({ created_at: "2026-12-03T11:58:00Z" })] }) },
      { "POST /purchase": () => jsonResponse({ bought: false, missing: "10" }) },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Pay 1 month" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("moving up (D15)", () => {
  const preview = { plan: "PREMIUM", until: "2026-12-09T23:59:59Z" };
  const armed = { plan: "PRO", period: "YEAR", price: "100", missing: "100" };

  it("says what the days left become and the new date before anything is sent, and charges nothing", async () => {
    const { sent } = serve({ billing: billingBody({ move_up: preview }) });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move up to Premium" }));

    const dialog = await screen.findByRole("dialog", { name: "Move up to Premium" });
    expect(dialog).toHaveTextContent(
      "Premium applies from today, with 25 own strategies and 25 subscriptions. Your 12 days left of Pro are worth 6 days of Premium, which costs more, so your plan ends sooner. Nothing is charged now.",
    );
    expect(within(dialog).getByText("Pro until Dec 15, 2026")).toBeInTheDocument();
    expect(within(dialog).getByText("Premium until Dec 9, 2026")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("From Dec 9, 2026, every renewal is a full period of Premium: 20.00 USDT per month or 200.00 per year.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(sent).toEqual([]);
  });

  it("moves up with a POST of the plan and reads the plan again", async () => {
    const { sent } = serve(
      { billing: billingBody({ move_up: preview }) },
      {
        "POST /move-up": (_body, state) => {
          state.plan = pro({ plan: "PREMIUM", plan_until: "2026-12-09T23:59:59Z" });
          state.billing = { ...state.billing, move_up: null };
          return jsonResponse({ plan: "PREMIUM", plan_until: "2026-12-09T23:59:59Z" });
        },
      },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move up to Premium" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Move up to Premium" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(sent).toEqual([{ method: "POST", path: "/api/me/billing/move-up", body: { plan: "PREMIUM" } }]);
    const summary = screen.getByRole("region", { name: "Your plan" });
    await waitFor(() => expect(within(summary).getByText("Dec 9, 2026")).toBeInTheDocument());
  });

  it("says the pending purchase of the plan it leaves is cancelled, which the move up itself does", async () => {
    const { sent } = serve(
      { billing: billingBody({ move_up: preview, armed, deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }] }) },
      { "POST /move-up": () => jsonResponse({ plan: "PREMIUM", plan_until: "2026-12-09T23:59:59Z" }) },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move up to Premium" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("The pending purchase of 1 year of Pro is cancelled.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Move up to Premium" }));

    // The server cancels it in the move up's own transaction: the panel sends nothing more.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent.map((each) => `${each.method} ${each.path}`)).toEqual(["POST /api/me/billing/move-up"]);
  });

  it("does not say a pending purchase of the plan it moves to is cancelled, since it stays", async () => {
    serve({
      billing: billingBody({
        move_up: preview,
        armed: { ...armed, plan: "PREMIUM" },
        deposit_addresses: [{ network: "TRON", address: TRON_ADDRESS }],
      }),
    });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move up to Premium" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Move up to Premium");
    expect(dialog).not.toHaveTextContent("is cancelled");
  });

  it("words a refusal in the dialog and keeps it open", async () => {
    serve(
      { billing: billingBody({ move_up: preview }) },
      { "POST /move-up": () => jsonResponse({ detail: { error: "PLAN_NOT_RUNNING" } }, 409) },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move up to Premium" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Move up to Premium" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Your plan is not running, so there is no time left to move up.");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("offers no move up when the server previews none", async () => {
    serve({ billing: billingBody({ move_up: null }) });
    open();

    await screen.findByRole("region", { name: "Plans" });
    expect(screen.queryByRole("button", { name: "Move up to Premium" })).not.toBeInTheDocument();
  });
});

describe("moving down (D15)", () => {
  const premium = () => pro({ plan: "PREMIUM", active: { strategies: 14, subscriptions: 6 } });

  it("explains that it applies at the period's end, with what stays active, and sends nothing until confirmed", async () => {
    const { sent } = serve({ plan: premium() });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move down to Pro" }));

    const dialog = await screen.findByRole("dialog", { name: "Move down to Pro" });
    expect(dialog).toHaveTextContent("Your Premium plan continues until Dec 15, 2026, with what you already paid.");
    expect(within(dialog).getByText("Until Dec 15, 2026")).toBeInTheDocument();
    expect(within(dialog).getByText("From Dec 16, 2026")).toBeInTheDocument();
    expect(within(dialog).getByText("Pro, 10.00 USDT per month")).toBeInTheDocument();
    expect(dialog).toHaveTextContent(
      "With Pro, 10 own strategies and 10 subscriptions stay active; today you have 14 and 6. What exceeds Pro stops opening positions that day.",
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(sent).toEqual([]);
  });

  it("does not say anything exceeds the new plan when nothing does", async () => {
    serve({ plan: pro({ plan: "PREMIUM", active: { strategies: 3, subscriptions: 2 } }) });
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move down to Pro" }));

    expect(await screen.findByRole("dialog")).not.toHaveTextContent("stops opening positions");
  });

  it("saves the plan the next renewal buys, keeping the renewal's other settings", async () => {
    const { sent } = serve(
      { plan: premium(), billing: billingBody({ auto_renew: true, renewal_period: "YEAR", balance: "500" }) },
      {
        "PUT /renewal": (body, state) => {
          state.billing = { ...state.billing, ...body };
          return jsonResponse(null, 204);
        },
      },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Move down to Pro" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Move down to Pro" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(sent).toEqual([
      { method: "PUT", path: "/api/me/billing/renewal", body: { auto_renew: true, period: "YEAR", renewal_plan: "PRO" } },
    ]);
    expect(await screen.findByText("Starts Dec 16, 2026")).toBeInTheDocument();
  });

  it("lets the user stay on the plan they have by clearing the plan the renewal buys", async () => {
    const { sent } = serve(
      { plan: premium(), billing: billingBody({ renewal_plan: "PRO" }) },
      {
        "PUT /renewal": (body, state) => {
          state.billing = { ...state.billing, ...body };
          return jsonResponse(null, 204);
        },
      },
    );
    open();

    fireEvent.click(await screen.findByRole("button", { name: "Stay on Premium" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Move down to Pro" })).toBeInTheDocument());
    expect(sent).toEqual([
      { method: "PUT", path: "/api/me/billing/renewal", body: { auto_renew: false, period: "MONTH", renewal_plan: null } },
    ]);
  });

  it("offers a lower plan to pay for no longer than a move down while the higher one runs: no Pay on it", async () => {
    serve({ plan: premium() });
    open();

    const plans = await screen.findByRole("region", { name: "Plans" });
    expect(within(plans).getAllByRole("button", { name: /^Pay 1 month$/ })).toHaveLength(1);
  });
});

describe("the history of payments", () => {
  const entries = [
    entry({
      kind: "PURCHASE",
      amount: "-10",
      balance_after: "0",
      plan: "PRO",
      period: "MONTH",
      network: null,
      tx_id: null,
      plan_until_after: "2026-12-15T23:59:59Z",
      created_at: "2026-11-14T10:01:00Z",
    }),
    entry({ amount: "10", balance_after: "10" }),
    entry({
      kind: "RENEWAL_NOT_DONE",
      amount: "0",
      balance_after: "0",
      plan: "PRO",
      period: "MONTH",
      network: null,
      tx_id: null,
      created_at: "2026-11-13T10:00:00Z",
    }),
    entry({
      amount: "9",
      balance_after: "9",
      network: "BSC",
      tx_id: "0xc4e81077b1d6aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa77b1d6:3",
      created_at: "2026-10-10T10:00:00Z",
    }),
    entry({
      kind: "MOVE_UP",
      amount: "0",
      balance_after: "9",
      plan: "PREMIUM",
      period: "MONTH",
      network: null,
      tx_id: null,
      plan_until_after: "2026-12-09T23:59:59Z",
      created_at: "2026-10-09T10:00:00Z",
    }),
  ];

  it("lists each movement with its network, its transaction, the amount and the balance after", async () => {
    serve({ billing: billingBody({ entries }) });
    open();

    const history = await screen.findByRole("region", { name: "Payment history" });
    expect(within(history).getByTestId("plan-history-count")).toHaveTextContent("4 movements");
    const table = within(history).getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((head) => head.textContent)).toEqual([
      "Date",
      "Movement",
      "Network",
      "Transaction",
      "Amount (USDT)",
      "Balance (USDT)",
    ]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent))).toEqual([
      ["Nov 14, 2026", "Plan Pro, 1 monthuntil Dec 15, 2026", "—", "—", "-10.00", "0.00"],
      ["Nov 14, 2026", "Payment received", "TRON", "a91f0c…e83c07", "+10.00", "10.00"],
      ["Oct 10, 2026", "Payment received", "BNB Chain", "0xc4e810…77b1d6", "+9.00", "9.00"],
      ["Oct 9, 2026", "Moved up to Premiumuntil Dec 9, 2026", "—", "—", "0.00", "9.00"],
    ]);
  });

  it("links each transaction to its network's explorer, by the hash alone", async () => {
    serve({ billing: billingBody({ entries }) });
    open();

    const history = await screen.findByRole("region", { name: "Payment history" });
    const links = within(history).getAllByRole("link");
    expect(links[0]).toHaveAttribute("href", "https://tronscan.org/#/transaction/a91f0cdeadbeefe83c07");
    expect(links[0]).toHaveAttribute("title", "View on the TRON explorer");
    expect(links[1]).toHaveAttribute(
      "href",
      "https://bscscan.com/tx/0xc4e81077b1d6aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa77b1d6",
    );
    expect(links[1]).toHaveAttribute("rel", "noreferrer");
  });

  it("says so when nothing has moved the balance", async () => {
    serve();
    open();

    const history = await screen.findByRole("region", { name: "Payment history" });
    expect(within(history).getByText("Nothing has moved your balance yet.")).toBeInTheDocument();
    expect(within(history).queryByRole("table")).not.toBeInTheDocument();
    expect(within(history).getByTestId("plan-history-count")).toHaveTextContent("0 movements");
  });
});

describe("in Spanish", () => {
  it("speaks to the user with usted, as the prototype does", async () => {
    await act(() => i18n.changeLanguage("es"));
    serve({ billing: billingBody({ entries: [], armed: { plan: "PRO", period: "YEAR", price: "100", missing: "100" } }) });
    open();

    const pending = await screen.findByRole("region", { name: "Pago pendiente: 1 año de Pro" });
    expect(within(pending).getByText("Su dirección de depósito en TRON")).toBeInTheDocument();
    expect(within(pending).getByText("Cancelar la compra")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Su plan" })).toBeInTheDocument();
    expect(screen.getByText("4 de 10 · 3 de 10")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Historial de pagos" })).toBeInTheDocument();
  });
});
