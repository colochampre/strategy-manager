import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Sidebar } from "@/shared/layout/Sidebar";
import { useSidebarStore } from "@/shared/layout/sidebar-store";
import { jsonResponse, renderAt, SIGNED_UP, stubApi, unlock } from "@/test/harness";

const USER = { email: "a@example.com", mode: "SIMULATION", dry_run_brake: true, is_admin: false, ...SIGNED_UP, display_name: "Ana" };

function nav() {
  return screen.getByRole("navigation", { name: "Sections" });
}

function draw(path = "/") {
  stubApi({ kind: "ok", body: {} }, [], { kind: "ok", body: [] }, {}, (url) =>
    url.endsWith("/api/me") ? Promise.resolve(jsonResponse(USER)) : undefined,
  );
  renderAt(<Sidebar />, path);
}

beforeEach(() => {
  unlock();
  useSidebarStore.setState({ collapsed: false });
});

afterEach(() => {
  vi.unstubAllGlobals();
  useSidebarStore.setState({ collapsed: false });
});

describe("My account in the sidebar's foot (PP.5e, ex25)", () => {
  it("is a group that names the person and opens upward into General and Plan", async () => {
    draw("/");

    const group = await within(nav()).findByRole("button", { name: /My account/ });
    await waitFor(() => expect(group).toHaveTextContent("Ana"));
    expect(group).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(group);

    expect(group).toHaveAttribute("aria-expanded", "true");
    expect(within(nav()).getByRole("link", { name: "General" })).toHaveAttribute("href", "/settings");
    expect(within(nav()).getByRole("link", { name: "Plan" })).toHaveAttribute("href", "/settings/plan");
    // Upward: the list is drawn before the button in the foot, so the button stays put when it opens.
    const panel = group.parentElement?.querySelector("[data-group-panel]") as HTMLElement;
    expect(panel.compareDocumentPosition(group) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("is open on the Plan page, with Plan marking the current page and General not", async () => {
    draw("/settings/plan");

    const group = await within(nav()).findByRole("button", { name: /My account/ });
    expect(group).toHaveAttribute("aria-expanded", "true");
    expect(within(nav()).getByRole("link", { name: "Plan" })).toHaveAttribute("aria-current", "page");
    expect(within(nav()).getByRole("link", { name: "General" })).not.toHaveAttribute("aria-current");
  });

  it("is open on General, which stays the page of today, and marks only General", async () => {
    draw("/settings");

    const group = await within(nav()).findByRole("button", { name: /My account/ });
    expect(group).toHaveAttribute("aria-expanded", "true");
    expect(within(nav()).getByRole("link", { name: "General" })).toHaveAttribute("aria-current", "page");
    expect(within(nav()).getByRole("link", { name: "Plan" })).not.toHaveAttribute("aria-current");
  });

  it("opens the sidebar when pressed while it is collapsed, so its pages stay reachable", async () => {
    useSidebarStore.setState({ collapsed: true });
    draw("/");

    fireEvent.click(await within(nav()).findByRole("button", { name: /My account/ }));

    expect(useSidebarStore.getState().collapsed).toBe(false);
  });
});
