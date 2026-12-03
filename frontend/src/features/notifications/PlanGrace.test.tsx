import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { NotificationRow } from "@/features/notifications/NotificationRow";
import type { NotificationItem } from "@/shared/api/notifications";
import i18n from "@/shared/i18n";
import { renderAt } from "@/test/harness";

function item(event: string, overrides: Partial<NotificationItem> = {}): NotificationItem {
  return {
    id: `plan:${event}`,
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
    detail: { plan: "PRO", grace_until: "2026-12-08T23:59:59Z" },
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

describe("the plan's grace notices (PP.4, ex24)", () => {
  it("tells in English that the plan lapsed and until when the grace runs, with a link to My strategies", () => {
    const row = open(item("PLAN_GRACE_STARTED"));

    expect(within(row).getByText("Your Pro plan has expired")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "You have 7 days of grace, until Dec 8, 2026. Choose what stays active with Free in My strategies.",
    );
    expect(within(row).getByRole("link", { name: "My strategies" })).toHaveAttribute("href", "/strategies/authored");
    expect(row).not.toHaveTextContent(/null|undefined|Unknown/);
  });

  it("tells it in Spanish, in usted, the plan by its own name", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PLAN_GRACE_STARTED", { detail: { plan: "PREMIUM", grace_until: "2026-12-08T23:59:59Z" } }));

    expect(within(row).getByText("Su plan Premium venció")).toBeInTheDocument();
    expect(row).toHaveTextContent("Tiene 7 días de gracia, hasta el 8 dic 2026. Elija qué sigue activo con Free en Mis estrategias.");
  });

  it("tells a day before the end that things stop opening the day after the grace, their closes going on", () => {
    const row = open(item("PLAN_GRACE_ENDING"));

    expect(within(row).getByText("The grace of your Pro plan ends tomorrow")).toBeInTheDocument();
    expect(row).toHaveTextContent("Whatever goes past Free stops opening positions on Dec 9, 2026; its closes keep running.");
    expect(within(row).getByRole("link", { name: "My strategies" })).toHaveAttribute("href", "/strategies/authored");
  });

  it("tells the last day in Spanish, in usted", async () => {
    await i18n.changeLanguage("es");
    const row = open(item("PLAN_GRACE_ENDING"));

    expect(within(row).getByText("Mañana termina la gracia de su plan Pro")).toBeInTheDocument();
    expect(row).toHaveTextContent("Lo que exceda Free deja de abrir posiciones el 9 dic 2026; sus cierres siguen.");
  });

  it("falls to the generic line, never a blank or a null, when the detail is not what the server promised", () => {
    const row = open(item("PLAN_GRACE_STARTED", { detail: {} }));

    expect(row).not.toHaveTextContent(/null|undefined|Invalid/);
    expect(within(row).getByText("Notification")).toBeInTheDocument();
  });
});
