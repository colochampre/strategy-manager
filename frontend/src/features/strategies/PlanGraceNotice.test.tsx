import { fireEvent, screen } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PlanGraceNotice } from "@/features/strategies/PlanGraceNotice";
import i18n from "@/shared/i18n";
import { jsonResponse, myPlan, renderAt, stubApi, unlock } from "@/test/harness";

/** Dec 3, 2026, UTC: three days into the grace of ex24, which runs until Dec 8. Only `Date` is faked. */
const NOW = new Date("2026-12-03T12:00:00Z");

function draw(plan: Record<string, unknown>) {
  stubApi({ kind: "ok", body: {} }, [], { kind: "ok", body: [] }, {}, (url) =>
    url.endsWith("/api/me/plan") ? Promise.resolve(jsonResponse(plan)) : undefined,
  );
  renderAt(
    <Routes>
      <Route path="/strategies" element={<PlanGraceNotice />} />
      <Route path="/settings/plan" element={<p>the plan view</p>} />
    </Routes>,
    "/strategies",
  );
}

beforeEach(() => {
  unlock();
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
});

afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

describe("the grace notice's way to renew (PP.5e, D10)", () => {
  it("offers Renew beside choosing what stays active, and leads to the Plan view", async () => {
    draw(myPlan());

    const renew = await screen.findByRole("link", { name: "Renew" });
    expect(screen.getByRole("button", { name: "Choose what stays active" })).toBeInTheDocument();
    expect(renew).toHaveAttribute("href", "/settings/plan");
    fireEvent.click(renew);

    expect(await screen.findByText("the plan view")).toBeInTheDocument();
  });

  it("still offers Renew once a choice is saved, beside Change", async () => {
    draw(myPlan({ choice_made: true }));

    expect(await screen.findByRole("link", { name: "Renew" })).toHaveAttribute("href", "/settings/plan");
    expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
  });

  it("says Renovar in Spanish", async () => {
    await i18n.changeLanguage("es");
    draw(myPlan());

    expect(await screen.findByRole("link", { name: "Renovar" })).toHaveAttribute("href", "/settings/plan");
  });

  it("draws nothing, so no Renew either, when the plan is not in its grace", async () => {
    draw(myPlan({ grace_until: null, falls_back_to: null }));

    await vi.waitFor(() => expect(screen.queryByRole("link", { name: "Renew" })).not.toBeInTheDocument());
  });
});
