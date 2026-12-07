import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { NotificationRow } from "@/features/notifications/NotificationRow";
import type { NotificationItem } from "@/shared/api/notifications";
import i18n from "@/shared/i18n";
import { renderAt } from "@/test/harness";

function item(event: string, detail: Record<string, string>): NotificationItem {
  return {
    id: `renewal:${event}`,
    kind: "NOTICE",
    event,
    occurred_at: "2026-12-03T12:00:00Z",
    reason: null,
    strategy_id: null,
    strategy_name: null,
    exchange: null,
    venue: null,
    pair: null,
    side: null,
    rehearsal: false,
    currency: null,
    entry_price: null,
    exit_price: null,
    pnl: null,
    leverage: null,
    close_cause: null,
    detail,
  };
}

const RENEWED = {
  plan: "PRO",
  period: "YEAR",
  price: "100",
  plan_until: "2027-12-15T23:59:59+00:00",
  balance: "5",
};
const NOT_RENEWED = {
  plan: "PRO",
  period: "YEAR",
  price: "100",
  balance: "40",
  grace_until: "2026-12-22T23:59:59+00:00",
};

function open(subject: NotificationItem) {
  renderAt(<NotificationRow item={subject} />, "/notifications");
  return screen.getByTestId("notification");
}

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("the notices of an automatic renewal (PP.5d, ex25)", () => {
  it("tells in English that the plan renewed by itself", () => {
    const row = open(item("PLAN_RENEWED", RENEWED));

    expect(within(row).getByText("Your Pro plan renewed itself")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "100.00 USDT was drawn from your balance: Pro until Dec 15, 2027. Balance: 5.00 USDT.",
    );
    expect(row).not.toHaveTextContent(/null|undefined|Invalid|NaN/);
  });

  it("tells it in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PLAN_RENEWED", RENEWED));

    expect(within(row).getByText("Su plan Pro se renovó solo")).toBeInTheDocument();
    expect(row).toHaveTextContent("Se debitaron 100,00 USDT de su saldo: Pro hasta el 15 dic 2027. Saldo: 5,00 USDT.");
  });

  it("tells a renewal not done: the balance, the price of the period, nothing drawn and the grace", () => {
    const row = open(item("PLAN_NOT_RENEWED", NOT_RENEWED));

    expect(within(row).getByText("Your Pro plan could not be renewed")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "Your balance of 40.00 USDT does not cover 1 year (100.00 USDT) and nothing was drawn. The grace starts, until Dec 22, 2026.",
    );
  });

  it("tells the one not done in Spanish", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PLAN_NOT_RENEWED", NOT_RENEWED));

    expect(within(row).getByText("No se pudo renovar su plan Pro")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "Su saldo de 40,00 USDT no cubre 1 año (100,00 USDT) y no se debitó nada. Empieza la gracia, hasta el 22 dic 2026.",
    );
  });

  it("names the plan the renewal bought, Premium included, and a month", () => {
    const row = open(item("PLAN_NOT_RENEWED", { ...NOT_RENEWED, plan: "PREMIUM", period: "MONTH", price: "20" }));

    expect(within(row).getByText("Your Premium plan could not be renewed")).toBeInTheDocument();
    expect(row).toHaveTextContent("does not cover 1 month (20.00 USDT)");
  });

  it.each(["PLAN_RENEWED", "PLAN_NOT_RENEWED"])(
    "falls to the generic line, never a blank or a null, when %s has no detail",
    (event) => {
      const row = open(item(event, {}));

      expect(row).not.toHaveTextContent(/null|undefined|Invalid|NaN/);
      expect(within(row).getByText("Notification")).toBeInTheDocument();
    },
  );

  it.each([
    ["PLAN_RENEWED", { ...RENEWED, plan: "FREE" }],
    ["PLAN_RENEWED", { ...RENEWED, period: "WEEK" }],
    ["PLAN_RENEWED", { ...RENEWED, plan_until: "soon" }],
    ["PLAN_RENEWED", { ...RENEWED, price: "lots" }],
    ["PLAN_NOT_RENEWED", { ...NOT_RENEWED, grace_until: "soon" }],
    ["PLAN_NOT_RENEWED", { ...NOT_RENEWED, balance: "x" }],
  ])("falls to the generic line when %s carries a value it cannot read", (event, detail) => {
    const row = open(item(event, detail));

    expect(row).not.toHaveTextContent(/null|undefined|Invalid|NaN/);
    expect(within(row).getByText("Notification")).toBeInTheDocument();
  });
});
