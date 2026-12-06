import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { NotificationRow } from "@/features/notifications/NotificationRow";
import type { NotificationItem } from "@/shared/api/notifications";
import i18n from "@/shared/i18n";
import { renderAt } from "@/test/harness";

function item(event: string, detail: Record<string, string>): NotificationItem {
  return {
    id: `payment:${event}`,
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

const PURCHASED = {
  amount: "100",
  network: "TRON",
  plan: "PRO",
  period: "YEAR",
  plan_until: "2027-12-15T23:59:59+00:00",
  balance: "0",
};
const SHORT = { amount: "9", network: "BSC", balance: "9", plan: "PRO", period: "MONTH", price: "10", missing: "1" };
const BALANCE = { amount: "40", network: "BSC", balance: "40" };

function open(subject: NotificationItem) {
  renderAt(<NotificationRow item={subject} />, "/notifications");
  return screen.getByTestId("notification");
}

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("the notices of a payment (PP.5c, ex25)", () => {
  it("tells in English that the plan was bought", () => {
    const row = open(item("PAYMENT_PURCHASED", PURCHASED));

    expect(within(row).getByText("We received your payment of 100.00 USDT via TRON")).toBeInTheDocument();
    expect(row).toHaveTextContent("Your Pro plan was extended by a year, until Dec 15, 2027. Balance: 0.00 USDT.");
    expect(row).not.toHaveTextContent(/null|undefined|Invalid|NaN/);
  });

  it("tells it in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PAYMENT_PURCHASED", PURCHASED));

    expect(within(row).getByText("Recibimos su pago de 100,00 USDT por TRON")).toBeInTheDocument();
    expect(row).toHaveTextContent("Su plan Pro se extendió un año, hasta el 15 dic 2027. Saldo: 0,00 USDT.");
  });

  it("tells a payment short of the purchase, with what is missing", () => {
    const row = open(item("PAYMENT_SHORT", SHORT));

    expect(within(row).getByText("We received 9.00 USDT, less than the price (10.00)")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "It stayed in your balance, which is now 9.00 USDT. The purchase of 1 month of Pro is waiting for 1.00 USDT more.",
    );
  });

  it("tells the short one in Spanish", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PAYMENT_SHORT", SHORT));

    expect(within(row).getByText("Recibimos 9,00 USDT, menos que el precio (10,00)")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "Quedó en su saldo, que ahora es de 9,00 USDT. La compra de 1 mes de Pro espera 1,00 USDT más.",
    );
  });

  it("tells a payment with no purchase pending, the network by its name", () => {
    const row = open(item("PAYMENT_BALANCE", BALANCE));

    expect(within(row).getByText("We received 40.00 USDT via BNB Chain")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "You had no purchase pending: it stayed in your balance, which is now 40.00 USDT, for your next payment or the automatic renewal.",
    );
  });

  it("tells it in Spanish", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PAYMENT_BALANCE", BALANCE));

    expect(within(row).getByText("Recibimos 40,00 USDT por BNB Chain")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "No tenía una compra pendiente: quedó en su saldo, que ahora es de 40,00 USDT, para su próximo pago o la renovación automática.",
    );
  });

  it.each(["PAYMENT_PURCHASED", "PAYMENT_SHORT", "PAYMENT_BALANCE"])(
    "falls to the generic line, never a blank or a null, when %s has no detail",
    (event) => {
      const row = open(item(event, {}));

      expect(row).not.toHaveTextContent(/null|undefined|Invalid|NaN/);
      expect(within(row).getByText("Notification")).toBeInTheDocument();
    },
  );
});
