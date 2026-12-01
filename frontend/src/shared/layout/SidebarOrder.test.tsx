import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { storageKeyOf } from "@/features/notifications/lastOpened";
import i18n from "@/shared/i18n";
import { AppShell } from "@/shared/layout/AppShell";
import { useSidebarStore } from "@/shared/layout/sidebar-store";
import type { CredentialsStub } from "@/test/harness";
import { emptyKey, jsonResponse, lock, renderAt, SIGNED_IN_EMAIL, storedKey, stubApi, unlock } from "@/test/harness";

/** Before anything the bell could report arrived, so the server's answer alone decides the dots. */
const LONG_AGO = "2026-11-20T00:00:00.000Z";

const NO_EXCHANGE: CredentialsStub = { kind: "ok", body: [emptyKey("bybit"), emptyKey("binance")] };
const ONE_EXCHANGE: CredentialsStub = { kind: "ok", body: [storedKey("bybit"), emptyKey("binance")] };

/** The admin's shell, with what arrived since the bell was last opened and the exchange keys the server lists. */
function shell(kinds: string[] = [], credentials: CredentialsStub = ONE_EXCHANGE, path = "/") {
  window.localStorage.setItem(storageKeyOf(SIGNED_IN_EMAIL), LONG_AGO);
  stubApi(
    { kind: "ok", body: { status: "ok", dry_run: true } },
    [],
    { kind: "ok", body: [] },
    {},
    (url) => (url.includes("/api/notifications/unseen") ? Promise.resolve(jsonResponse({ kinds })) : undefined),
    {},
    credentials,
  );
  renderAt(
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<p>home body</p>} />
      </Route>
    </Routes>,
    path,
  );
}

function sidebar() {
  return screen.getAllByRole("navigation", { name: /^(Sections|Secciones)$/ })[0] as HTMLElement;
}

/** The names of the rows of one part of the sidebar, links and group buttons alike, in the order they are drawn. */
function rows(part: HTMLElement): string[] {
  return [...part.querySelectorAll(":scope > a, :scope > div > button")].map((row) => row.textContent?.trim() ?? "");
}

function parts(nav: HTMLElement) {
  const foot = nav.querySelector("div.mt-auto.border-t") as HTMLElement;
  const main = foot.previousElementSibling as HTMLElement;
  return { main, foot };
}

beforeEach(() => {
  unlock();
  window.localStorage.clear();
  useSidebarStore.setState({ collapsed: false });
});
afterEach(async () => {
  vi.unstubAllGlobals();
  lock();
  useSidebarStore.setState({ collapsed: false });
  await act(() => i18n.changeLanguage("en"));
});

describe("the sidebar's order (sidebar-order S1)", () => {
  it("lists Overview, My trades, Strategies, Notifications and Guide, and Link exchange first in the foot", async () => {
    shell();
    await within(sidebar()).findByRole("button", { name: "Administration" });

    const { main, foot } = parts(sidebar());
    expect(rows(main)).toEqual(["Overview", "My trades", "Strategies", "Notifications", "Guide"]);
    expect(rows(foot).slice(0, 2)).toEqual(["Link exchange", "Administration"]);
    expect(within(foot).getByRole("link", { name: "Link exchange" })).toHaveAttribute("href", "/exchanges");
  });

  it("is the same in Spanish", async () => {
    await act(() => i18n.changeLanguage("es"));
    shell();
    await within(sidebar()).findByRole("button", { name: "Administración" });

    const { main, foot } = parts(sidebar());
    expect(rows(main)).toEqual(["Panel de control", "Mis operaciones", "Estrategias", "Notificaciones", "Guía"]);
    expect(rows(foot)[0]).toBe("Vincular exchange");
  });

  it("is the same in the phone's menu", async () => {
    shell();
    fireEvent.click(await screen.findByRole("button", { name: "Open the menu" }));
    const drawer = await screen.findByRole("dialog");
    const nav = within(drawer).getByRole("navigation", { name: "Sections" });
    await within(nav).findByRole("button", { name: "Administration" });

    const { main, foot } = parts(nav);
    expect(rows(main)).toEqual(["Overview", "My trades", "Strategies", "Notifications", "Guide"]);
    expect(rows(foot).slice(0, 2)).toEqual(["Link exchange", "Administration"]);
  });
});

describe("the dot on Notifications (sidebar-order S2)", () => {
  it("is lit in the colour of the bell's dot while the bell's is", async () => {
    shell(["SAFETY", "OPERATION"]);

    const item = within(sidebar()).getByRole("link", { name: "Notifications" });
    const dot = await within(item).findByTestId("nav-dot-notifications");
    expect(dot).toHaveAttribute("data-kind", "SAFETY");
    expect(dot).toHaveClass("bg-notif-safety");
    expect(await screen.findByTestId("bell-dot")).toHaveAttribute("data-kind", "SAFETY");
  });

  it("is not there when nothing new arrived", async () => {
    shell([]);
    await within(sidebar()).findByRole("button", { name: "Administration" });
    await waitFor(() => expect(within(sidebar()).getByRole("link", { name: "Notifications" })).toBeInTheDocument());

    expect(screen.queryByTestId("nav-dot-notifications")).not.toBeInTheDocument();
  });
});

describe("the dot on Link exchange (sidebar-order S2)", () => {
  it("is lit in amber while the user has no exchange connected", async () => {
    shell([], NO_EXCHANGE);

    const item = within(sidebar()).getByRole("link", { name: "Link exchange" });
    const dot = await within(item).findByTestId("nav-dot-exchanges");
    expect(dot).toHaveClass("bg-decision");
    expect(dot).toHaveAttribute("aria-hidden", "true");
  });

  it("goes once an exchange is connected", async () => {
    shell([], ONE_EXCHANGE);
    await within(sidebar()).findByRole("button", { name: "Administration" });
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(screen.queryByTestId("nav-dot-exchanges")).not.toBeInTheDocument();
  });
});

describe("where the dots sit (sidebar-order S2, L3)", () => {
  it("in the chevrons' column while the sidebar is open: 8 px, 4 px in from the row's right padding", async () => {
    shell(["NOTICE"], NO_EXCHANGE);

    for (const id of ["nav-dot-notifications", "nav-dot-exchanges"]) {
      const dot = (await within(sidebar()).findAllByTestId(id))[0]!;
      expect(dot).toHaveClass("size-2", "mr-1", "shrink-0", "rounded-full");
      expect(dot).not.toHaveClass("absolute");
    }
  });

  it("at the icon's corner while the sidebar is collapsed", async () => {
    useSidebarStore.setState({ collapsed: true });
    shell(["NOTICE"], NO_EXCHANGE);

    for (const id of ["nav-dot-notifications", "nav-dot-exchanges"]) {
      const dot = (await within(sidebar()).findAllByTestId(id))[0]!;
      expect(dot).toHaveClass("absolute", "right-3", "top-2", "ring-2", "ring-panel");
    }
  });
});
