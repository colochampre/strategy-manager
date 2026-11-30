import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { NotificationRow } from "@/features/notifications/NotificationRow";
import type { NotificationItem } from "@/shared/api/notifications";
import i18n from "@/shared/i18n";
import { renderAt } from "@/test/harness";

function item(overrides: Partial<NotificationItem> = {}): NotificationItem {
  return {
    id: "alert:1",
    kind: "NOTICE",
    event: "ALERT_EXPIRING",
    occurred_at: "2026-11-28T12:00:00Z",
    reason: null,
    strategy_id: "s1",
    strategy_name: "Trend Rider 4h",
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
    detail: { expires_on: "2026-12-05", days_before: "7" },
    ...overrides,
  };
}

function open(subject: NotificationItem) {
  renderAt(<NotificationRow item={subject} />, "/notifications");
  return screen.getByTestId("notification");
}

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("the ALERT_EXPIRING notice (MT.1)", () => {
  it("tells a week's warning in English, with a link to the strategy's page", async () => {
    const row = open(item());

    expect(within(row).getByText("Your TradingView alert expires soon")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "The alert of Trend Rider 4h expires on Dec 5, 2026, in 7 days. Renew it in TradingView and update the date in the strategy.",
    );
    expect(within(row).getByRole("link", { name: "Open strategy" })).toHaveAttribute("href", "/strategies/s1");
    expect(row).not.toHaveTextContent(/Guide|null|undefined/);
  });

  it("tells the day's warning in English, with the same link", () => {
    const row = open(item({ detail: { expires_on: "2026-12-05", days_before: "0" } }));

    expect(within(row).getByText("Your TradingView alert expires today")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "The alert of Trend Rider 4h expires on Dec 5, 2026. If you already renewed it, update the date in the strategy; if not, the strategy will stop receiving signals.",
    );
    expect(within(row).getByRole("link", { name: "Open strategy" })).toHaveAttribute("href", "/strategies/s1");
  });

  it("tells a week's warning in Spanish, in usted, with a link to the strategy's page", async () => {
    await i18n.changeLanguage("es");
    const row = open(item());

    expect(within(row).getByText("Su alerta de TradingView vence pronto")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "La alerta de Trend Rider 4h vence el 5 dic 2026, en 7 días. Renuévela en TradingView y actualice la fecha en la estrategia.",
    );
    expect(within(row).getByRole("link", { name: "Abrir estrategia" })).toHaveAttribute("href", "/strategies/s1");
    expect(row).not.toHaveTextContent("Guía");
  });

  it("tells the day's warning in Spanish, in usted, with the same link", async () => {
    await i18n.changeLanguage("es");
    const row = open(item({ detail: { expires_on: "2026-12-05", days_before: "0" } }));

    expect(within(row).getByText("Su alerta de TradingView vence hoy")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "La alerta de Trend Rider 4h vence el 5 dic 2026. Si ya la renovó, actualice la fecha en la estrategia; si no, la estrategia dejará de recibir señales.",
    );
    expect(within(row).getByRole("link", { name: "Abrir estrategia" })).toHaveAttribute("href", "/strategies/s1");
  });

  it("draws no link when the notice names no strategy", () => {
    const row = open(item({ strategy_id: null }));

    expect(within(row).queryByRole("link")).not.toBeInTheDocument();
  });

  it("still tells an existing event as before (a refused opening on a key links to Link exchange)", () => {
    const row = open(
      item({ event: "OPENING_REFUSED", reason: "EXCHANGE_HAS_NO_KEY", exchange: "bybit", detail: {} }),
    );

    expect(within(row).getByText("Opening refused in Trend Rider 4h")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "Link exchange" })).toHaveAttribute("href", "/exchanges");
  });
});
