import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import { assignDepositAddress, cancelPurchase, fetchMyBilling, moveUp, purchase, saveRenewal } from "@/shared/api/my-billing";
import { billingBody, jsonResponse } from "@/test/harness";

afterEach(() => {
  vi.unstubAllGlobals();
});

function answer(response: Response | Promise<Response>) {
  const fetchMock = vi.fn().mockReturnValue(Promise.resolve(response));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function sent(fetchMock: ReturnType<typeof vi.fn>) {
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  return { path: url.replace(/^.*\/api/, ""), method: init.method ?? "GET", body: init.body === undefined ? null : JSON.parse(String(init.body)) };
}

describe("fetchMyBilling", () => {
  it("reads the balance, the prices, the limits, the renewal and the ledger from /api/me/billing", async () => {
    const fetchMock = answer(jsonResponse(billingBody()));

    const billing = await fetchMyBilling();

    expect(sent(fetchMock)).toEqual({ path: "/me/billing", method: "GET", body: null });
    expect(billing.balance).toBe("0");
    expect(billing.prices.PRO.YEAR).toBe("100");
    expect(billing.limits.PREMIUM).toEqual({ strategies: 25, subscriptions: 25 });
  });

  it.each([
    ["a balance that is not a decimal", { balance: "lots" }],
    ["prices without a year", { prices: { PRO: { MONTH: "10" }, PREMIUM: { MONTH: "20", YEAR: "200" } } }],
    ["no limits", { limits: undefined }],
    ["an entry of an unknown kind", { entries: [{ kind: "GIFT" }] }],
    ["an armed purchase of Free", { armed: { plan: "FREE", period: "MONTH", price: "0", missing: "0" } }],
    ["an address on an unknown network", { deposit_addresses: [{ network: "SOLANA", address: "x" }] }],
  ])("refuses an answer with %s, so a malformed body never reads as a balance", async (_label, override) => {
    answer(jsonResponse(billingBody(override)));

    await expect(fetchMyBilling()).rejects.toBeInstanceOf(ApiError);
  });
});

describe("the writes", () => {
  it("asks for the address of a network with its name in the body", async () => {
    const fetchMock = answer(jsonResponse({ network: "TRON", address: "TPm8bK3vQx7RfYs2Lw9NcJd4HzUe6Ga1Wt" }));

    await expect(assignDepositAddress("TRON")).resolves.toEqual({
      kind: "done",
      value: { network: "TRON", address: "TPm8bK3vQx7RfYs2Lw9NcJd4HzUe6Ga1Wt" },
    });
    expect(sent(fetchMock)).toEqual({ path: "/me/billing/deposit-address", method: "POST", body: { network: "TRON" } });
  });

  it("pays a plan for a period and reads what is missing", async () => {
    const fetchMock = answer(jsonResponse({ bought: false, missing: "100" }));

    await expect(purchase("PRO", "YEAR")).resolves.toEqual({ kind: "done", value: { bought: false, missing: "100" } });
    expect(sent(fetchMock)).toEqual({ path: "/me/billing/purchase", method: "POST", body: { plan: "PRO", period: "YEAR" } });
  });

  it("cancels the armed purchase with a DELETE", async () => {
    const fetchMock = answer(jsonResponse(null, 204));

    await expect(cancelPurchase()).resolves.toEqual({ kind: "done", value: null });
    expect(sent(fetchMock)).toEqual({ path: "/me/billing/purchase", method: "DELETE", body: null });
  });

  it("moves up to a plan", async () => {
    const fetchMock = answer(jsonResponse({ plan: "PREMIUM", plan_until: "2026-12-09T23:59:59Z" }));

    await expect(moveUp("PREMIUM")).resolves.toEqual({
      kind: "done",
      value: { plan: "PREMIUM", plan_until: "2026-12-09T23:59:59Z" },
    });
    expect(sent(fetchMock)).toEqual({ path: "/me/billing/move-up", method: "POST", body: { plan: "PREMIUM" } });
  });

  it("saves the renewal's three settings with a PUT", async () => {
    const fetchMock = answer(jsonResponse(null, 204));

    await expect(saveRenewal({ auto_renew: true, period: "YEAR", renewal_plan: "PRO" })).resolves.toEqual({
      kind: "done",
      value: null,
    });
    expect(sent(fetchMock)).toEqual({
      path: "/me/billing/renewal",
      method: "PUT",
      body: { auto_renew: true, period: "YEAR", renewal_plan: "PRO" },
    });
  });

  it("answers a 409 by its code, whatever the wording", async () => {
    answer(jsonResponse({ detail: { error: "DOWNGRADE_APPLIES_AT_PERIOD_END", message: "x" } }, 409));

    await expect(purchase("PRO", "MONTH")).resolves.toEqual({ kind: "refused", code: "DOWNGRADE_APPLIES_AT_PERIOD_END" });
  });

  it.each([
    ["a server error", jsonResponse({ detail: "down" }, 500)],
    ["a 409 with no code", jsonResponse({ detail: "no" }, 409)],
    ["an answer that is not an address", jsonResponse({ network: "TRON" })],
  ])("answers %s as a failure", async (_label, response) => {
    answer(response);

    await expect(assignDepositAddress("TRON")).resolves.toEqual({ kind: "failed" });
  });
});
