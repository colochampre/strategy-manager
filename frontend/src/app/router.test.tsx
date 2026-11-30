import { fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import { lock, renderAt, strategyRoute, stubApi, unlock } from "@/test/harness";

const STRATEGY_ID = "5b0c7a52-6f43-4d6e-9c1c-0c2f3f3f2a11";

describe("route map", () => {
  beforeEach(() => {
    stubApi({ kind: "ok", body: { status: "ok", dry_run: true } });
    unlock();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    lock();
  });

  it("test_route_map_renders_overview_strategies_strategy_detail_settings_in_memory_router", async () => {
    stubApi({ kind: "ok", body: { status: "ok", dry_run: true } }, [], undefined, {}, strategyRoute(STRATEGY_ID, "Strategy"));
    const cases: Array<[string, string]> = [
      ["/", "Overview"],
      ["/strategies", "My subscriptions"],
      [`/strategies/${STRATEGY_ID}`, "Strategy"],
      ["/discrepancies", "Discrepancies"],
      ["/settings", "My account"],
      ["/exchanges", "Link exchange"],
      ["/guide", "Guide"],
    ];
    for (const [path, title] of cases) {
      const { unmount } = renderAt(<AppRoutes />, path);
      expect(await screen.findByRole("heading", { level: 1, name: title })).toBeInTheDocument();
      unmount();
    }
  });

  it("requests the strategy named in the path and renders it", async () => {
    const fetchMock = stubApi({ kind: "ok", body: { status: "ok", dry_run: true } }, [], undefined, {}, strategyRoute(STRATEGY_ID, "Strategy"));
    renderAt(<AppRoutes />, `/strategies/${STRATEGY_ID}`);

    expect(await screen.findByRole("heading", { level: 1, name: "Strategy" })).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith(`/strategies/${STRATEGY_ID}`))).toBe(true);
  });

  it("test_unknown_path_renders_not_found_client_side", async () => {
    renderAt(<AppRoutes />, "/no/such/page");

    expect(await screen.findByRole("heading", { level: 1, name: "Page not found" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to overview" })).toHaveAttribute("href", "/");
  });

  it("keeps the shell around the not-found page", async () => {
    renderAt(<AppRoutes />, "/no/such/page");

    expect(await screen.findAllByRole("navigation", { name: "Sections" })).toHaveLength(1);
  });

  it("keeps the confirmed discrepancies reachable from the overview, behind the token gate", async () => {
    renderAt(<AppRoutes />, "/");

    // The admin's Administration group holds it, closed until it is pressed.
    fireEvent.click(await screen.findByRole("button", { name: /^Administration/ }));
    const links = await screen.findAllByRole("link", { name: /^Discrepancies/ });
    expect(links).toHaveLength(1);
    for (const link of links) expect(link).toHaveAttribute("href", "/discrepancies");
  });

  it("asks to sign in again instead of any page while signed out", async () => {
    lock();
    renderAt(<AppRoutes />, "/settings");

    expect(await screen.findByRole("button", { name: "Sign in again" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1, name: "My account" })).not.toBeInTheDocument();
  });
});
