import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "@/app/router";
import i18n from "@/shared/i18n";
import {
  adminUser,
  jsonResponse,
  renderAt,
  resetExchangeScope,
  seatSurvey,
  setViewport,
  SIGNED_UP,
  stubApi,
  unlock,
} from "@/test/harness";

/** The page's "today" is the 26th of November 2026, UTC; only `Date` is faked so the query client's timers run. */
const NOW = new Date("2026-11-26T12:00:00Z");

interface Put {
  url: string;
  body: unknown;
}

interface Served {
  puts: Put[];
  userGets: () => number;
  seatGets: () => number;
}

function serve(
  users: Record<string, unknown>[],
  seats: Record<string, unknown> | "fail" = seatSurvey(),
  answer: () => Response = () => jsonResponse(null, 204),
  me: Record<string, unknown> = {},
): Served {
  const puts: Put[] = [];
  let userGets = 0;
  let seatGets = 0;
  stubApi({ kind: "ok", body: {} }, [], { kind: "ok", body: [] }, {}, (url, init) => {
    if (url.endsWith("/plan") && init?.method === "PUT") {
      puts.push({ url, body: JSON.parse(String(init.body)) });
      return Promise.resolve(answer());
    }
    if (url.endsWith("/api/admin/users/seats")) {
      seatGets += 1;
      return Promise.resolve(seats === "fail" ? jsonResponse({ detail: "boom" }, 500) : jsonResponse(seats));
    }
    if (url.endsWith("/api/admin/users")) {
      userGets += 1;
      return Promise.resolve(jsonResponse(users));
    }
    if (url.endsWith("/api/me")) {
      return Promise.resolve(
        jsonResponse({ email: "owner@example.com", is_admin: true, mode: "LIVE", dry_run_brake: false, ...SIGNED_UP, ...me }),
      );
    }
    return undefined;
  });
  return { puts, userGets: () => userGets, seatGets: () => seatGets };
}

function open() {
  renderAt(<AppRoutes />, "/users");
}

async function rowOf(user: Record<string, unknown>, served = serve([user])) {
  void served;
  open();
  return screen.findByTestId("admin-user-row");
}

function tipOf(trigger: HTMLElement): string | null {
  fireEvent.mouseEnter(trigger);
  const text = screen.getByRole("tooltip").textContent;
  fireEvent.mouseLeave(trigger);
  return text;
}

beforeEach(() => {
  unlock();
  resetExchangeScope();
  setViewport("wide");
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
});

afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

describe("Users: the seat strip (ex22)", () => {
  it("draws one cell per seat: Admin, Premium, Pro, Free, then free, the last two dashed as the margin", async () => {
    serve([adminUser()]);
    open();

    const cells = await screen.findAllByTestId("seat-cell");
    const kinds = cells.map((cell) => cell.getAttribute("data-kind"));
    expect(kinds).toHaveLength(50);
    expect(kinds).toEqual([
      "admin",
      ...Array<string>(2).fill("premium"),
      ...Array<string>(6).fill("pro"),
      ...Array<string>(29).fill("free"),
      ...Array<string>(10).fill("empty"),
      ...Array<string>(2).fill("margin"),
    ]);
    expect(screen.getByRole("img", { name: "38 of 50 seats held" })).toBeInTheDocument();
    expect(cells[0]).toHaveClass("bg-ink-2");
    expect(cells[1]).toHaveClass("bg-gain");
    expect(cells[48]).toHaveClass("border-dashed");
  });

  it("says the seats held out of the limit and each count in its legend", async () => {
    serve([adminUser()]);
    open();

    const strip = await screen.findByTestId("seat-strip");
    expect(within(strip).getByTestId("seat-held")).toHaveTextContent("38 / 50");
    const legend = within(strip).getByRole("list", { name: "Seats by plan" });
    expect(within(legend).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Admin 1",
      "Premium 2",
      "Pro 6",
      "Free 29",
      "Free seats 12",
      "Margin 2",
    ]);
    expect(within(strip).getByText("9 users without a seat")).toBeInTheDocument();
  });

  it("says the margin and why in the legend's tip, and what the users without a seat get back", async () => {
    serve([adminUser()]);
    open();
    const strip = await screen.findByTestId("seat-strip");

    expect(tipOf(within(strip).getByText("Margin"))).toBe(
      "At least 2 seats are kept free. When fewer are left, the seat of whoever has gone longest without signing in is freed, Free users first.",
    );
    expect(tipOf(within(strip).getByText("9 users without a seat"))).toBe(
      "Cloudflare Access frees the seat of anyone who goes a month without signing in. They get it back when they sign in again, if seats are free.",
    );
  });

  it("says one user without a seat in the singular", async () => {
    serve([adminUser()], seatSurvey({ users_without_seat: 1 }));
    open();

    expect(await screen.findByText("1 user without a seat")).toBeInTheDocument();
  });

  it("draws no strip while no survey has run", async () => {
    serve([adminUser()], seatSurvey({ observed_at: null, held: 0, held_by_plan: { ADMIN: 0, PREMIUM: 0, PRO: 0, FREE: 0 } }));
    open();
    await screen.findByTestId("admin-user-row");

    await waitFor(() => expect(screen.queryByTestId("seat-strip")).not.toBeInTheDocument());
  });

  it("keeps the table when the survey cannot be read, and draws no strip", async () => {
    serve([adminUser()], "fail");
    open();

    expect(await screen.findByTestId("admin-user-row")).toBeInTheDocument();
    expect(screen.queryByTestId("seat-strip")).not.toBeInTheDocument();
  });

  it("speaks Spanish with its own words", async () => {
    await i18n.changeLanguage("es");
    serve([adminUser()]);
    open();

    const strip = await screen.findByTestId("seat-strip");
    expect(within(strip).getByText("Asientos de acceso")).toBeInTheDocument();
    expect(within(strip).getByText("9 usuarios sin asiento")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "38 de 50 asientos ocupados" })).toBeInTheDocument();
    expect(within(strip).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Admin 1",
      "Premium 2",
      "Pro 6",
      "Free 29",
      "Libres 12",
      "Margen 2",
    ]);
  });
});

describe("Users: the Plan column (ex22)", () => {
  it("replaces the Mode column with Plan, and puts the brake's note on Positions", async () => {
    serve([adminUser()], seatSurvey(), undefined, { dry_run_brake: true });
    open();
    await screen.findByTestId("admin-user-row");

    const heads = within(screen.getByRole("table")).getAllByRole("columnheader");
    expect(heads.map((head) => head.textContent)).toEqual([
      "User",
      "Identity",
      "Plan",
      "Keys",
      "Subs.",
      "Positions",
      "Last sign-in",
      "Actions",
    ]);
    const info = await screen.findByRole("img", { name: "Brake on" });
    expect(heads[5]).toContainElement(info);
    expect(tipOf(info.parentElement as HTMLElement)).toBe(
      "The dot is the mode the user chose: teal when live, grey in simulation. The brake is on: everyone trades in simulation, whatever mode they chose.",
    );
  });

  it("says no brake note on Positions while the brake is off", async () => {
    const row = await rowOf(adminUser());

    expect(within(row).queryByRole("img", { name: "Brake on" })).not.toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Brake on" })).not.toBeInTheDocument();
  });

  it("puts the user's mode as a dot before the Positions number: teal when live, grey in simulation", async () => {
    serve([adminUser(), adminUser({ id: "u2", email: "b@example.com", mode: "SIMULATION" })]);
    open();
    const rows = await screen.findAllByTestId("admin-user-row");

    const live = within(rows[0] as HTMLElement).getByTestId("admin-user-mode");
    expect(live).toHaveAccessibleName("Live");
    expect(live).toHaveClass("bg-gain");
    const simulation = within(rows[1] as HTMLElement).getByTestId("admin-user-mode");
    expect(simulation).toHaveAccessibleName("Simulation");
    expect(simulation).toHaveClass("bg-ink-3");
    const positions = within(rows[0] as HTMLElement).getByTestId("admin-user-positions");
    expect(live.closest("td")).toBe(positions.closest("td"));
    expect(live.compareDocumentPosition(positions) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(tipOf(live)).toBe("Live");
  });

  it("caps Identity at 140 px, the full name leading its tip", async () => {
    const row = await rowOf(
      adminUser({ identity: { first_name: "Tomás Agustín", last_name: "Quiroga Larrañaga", cuit: "20319876545", country: "AR" } }),
    );

    const identity = within(row).getByTestId("admin-user-identity");
    expect(identity).toHaveClass("max-w-[140px]", "truncate");
    expect(identity).toHaveTextContent("Tomás Agustín Quiroga Larrañaga");
    expect(tipOf(identity)).toBe("Tomás Agustín Quiroga Larrañaga · CUIT 20-31987654-5 · Argentina");
  });

  it("says no limit on the admin's own row, with no button", async () => {
    serve([adminUser({ email: "owner@example.com", plan: "PREMIUM", plan_until: "2027-01-01T00:00:00Z" })]);
    open();
    const row = await screen.findByTestId("admin-user-row");

    expect(within(row).getByTestId("admin-user-plan")).toHaveTextContent("No limit");
    expect(within(row).queryByRole("button", { name: /Premium|Pro|Free/ })).not.toBeInTheDocument();
  });

  it.each([
    ["FREE", null, "Free", "Change the plan", "text-ink-2"],
    ["PRO", "2026-12-03T00:00:00Z", "Pro", "Pro until Dec 3, 2026. Change the plan", "text-gain-bright"],
    ["PREMIUM", "2026-12-14T00:00:00Z", "Premium", "Premium until Dec 14, 2026. Change the plan", "text-ink"],
  ])("draws a %s user's pill as the button that changes it, its tip saying until when", async (plan, until, label, tip, tone) => {
    const row = await rowOf(adminUser({ plan, plan_until: until }));

    const pill = within(row).getByRole("button", { name: label });
    expect(pill).toHaveClass(tone);
    expect(tipOf(pill)).toBe(tip);
  });

  it("draws the plan the server says is in force, whatever the stored plan and date say", async () => {
    const row = await rowOf(adminUser({ plan: "PRO", plan_until: "2026-11-01T00:00:00Z", plan_in_force: "FREE" }));

    expect(within(row).getByRole("button", { name: "Free" })).toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Pro" })).not.toBeInTheDocument();
  });

  it("copies no rule: a plan the server keeps in force is Pro though its date is long past", async () => {
    const row = await rowOf(adminUser({ plan: "PRO", plan_until: "2026-01-01T00:00:00Z", plan_in_force: "PRO" }));

    expect(within(row).getByRole("button", { name: "Pro" })).toBeInTheDocument();
  });

  it("says in the tip of a plan in grace until when the grace runs, instead of when the plan ended", async () => {
    const row = await rowOf(
      adminUser({ plan: "PRO", plan_until: "2026-11-24T23:59:59Z", plan_in_force: "PRO", grace_until: "2026-12-01T23:59:59Z" }),
    );

    const pill = within(row).getByRole("button", { name: "Pro" });
    expect(tipOf(pill)).toBe("Pro in grace until Dec 1, 2026. Change the plan");
  });

  it("says it in Spanish, in the same place", async () => {
    await i18n.changeLanguage("es");
    const row = await rowOf(
      adminUser({ plan: "PRO", plan_until: "2026-11-24T23:59:59Z", plan_in_force: "PRO", grace_until: "2026-12-01T23:59:59Z" }),
    );

    expect(tipOf(within(row).getByRole("button", { name: "Pro" }))).toBe("Pro en gracia hasta el 1 dic 2026. Cambiar el plan");
  });

  it("draws a held seat's pill plain, and a user the survey has not seen too", async () => {
    serve([
      adminUser({ seat: { held: true, lost_at: null, lost_reason: null } }),
      adminUser({ id: "u2", email: "b@example.com", seat: null }),
    ]);
    open();
    const rows = await screen.findAllByTestId("admin-user-row");

    for (const row of rows) {
      expect(within(row).getByRole("button", { name: "Free" })).not.toHaveClass("border-dashed");
    }
  });

  it.each([
    [
      "MARGIN",
      "2026-11-21T10:00:00Z",
      "No seat since Nov 21, 2026: freed to keep the margin. They get it back when they sign in again. Change the plan",
    ],
    [
      "EXPIRED",
      "2026-11-21T10:00:00Z",
      "No seat since Nov 21, 2026: a month without signing in. They get it back when they sign in again. Change the plan",
    ],
    [null, null, "No seat. They get it back when they sign in again. Change the plan"],
  ])("draws a user without a seat (%s) as a dashed empty pill, since when and why in its tip", async (reason, lostAt, tip) => {
    const row = await rowOf(adminUser({ seat: { held: false, lost_at: lostAt, lost_reason: reason } }));

    const pill = within(row).getByRole("button", { name: "Free" });
    expect(pill).toHaveClass("border-dashed", "bg-transparent");
    expect(tipOf(pill)).toBe(tip);
  });

  it("puts a paid plan's end before the seat in the tip of a user without a seat", async () => {
    const row = await rowOf(
      adminUser({ plan: "PRO", plan_until: "2026-12-03T00:00:00Z", seat: { held: false, lost_at: null, lost_reason: null } }),
    );

    expect(tipOf(within(row).getByRole("button", { name: "Pro" }))).toBe(
      "Pro until Dec 3, 2026. No seat. They get it back when they sign in again. Change the plan",
    );
  });

  it("speaks Spanish with its own words", async () => {
    await i18n.changeLanguage("es");
    const row = await rowOf(adminUser({ plan: "PREMIUM", plan_until: "2026-12-14T00:00:00Z" }));

    expect(within(screen.getByRole("table")).getAllByRole("columnheader")[2]).toHaveTextContent("Plan");
    expect(tipOf(within(row).getByRole("button", { name: "Premium" }))).toBe("Premium hasta el 14 dic 2026. Cambiar el plan");
    expect(within(row).getByTestId("admin-user-mode")).toHaveAccessibleName("En vivo");
  });

  it("keeps the card's facts on a phone: the mode in words and the plan", async () => {
    setViewport("narrow");
    serve([adminUser({ plan: "PRO", plan_until: "2026-12-03T00:00:00Z" })]);
    open();
    const card = await screen.findByTestId("admin-user-row");

    expect(within(card).getByTestId("admin-user-mode")).toHaveTextContent("Live");
    expect(within(card).getByRole("button", { name: "Pro" })).toBeInTheDocument();
  });
});

async function openPanel(user: Record<string, unknown>, served: Served = serve([user])) {
  open();
  const row = await screen.findByTestId("admin-user-row");
  fireEvent.click(within(within(row).getByTestId("admin-user-plan")).getByRole("button"));
  const panel = await screen.findByRole("dialog");
  return { served, panel, row };
}

const PREMIUM_MARTIN = {
  plan: "PREMIUM",
  plan_until: "2026-12-14T00:00:00Z",
  email: "martin.ibarra@outlook.com",
  identity: { first_name: "Martín", last_name: "Ibarra", cuit: "20287654321", country: "AR" },
};

describe("Users: assigning a plan (ex23, D6, D7)", () => {
  it("opens under the pill, naming the user and today's plan and its end", async () => {
    const { panel, row } = await openPanel(adminUser(PREMIUM_MARTIN));

    expect(panel).toHaveAccessibleName("Plan of Martín Ibarra");
    expect(panel).toHaveTextContent("Plan of Martín Ibarra");
    expect(panel).toHaveTextContent("Today: Premium until Dec 14, 2026.");
    const group = within(panel).getByRole("radiogroup", { name: "Plan" });
    expect(within(group).getAllByRole("radio").map((radio) => radio.textContent)).toEqual(["Free", "Pro", "Premium"]);
    expect(within(group).getByRole("radio", { name: "Premium" })).toBeChecked();
    expect(within(panel).getByLabelText("Until")).toHaveValue("2026-12-14");
    // The pill is marked while its panel is open.
    expect(within(row).getByRole("button", { name: "Premium" })).toHaveClass("ring-2");
  });

  it("names a user who has not signed up by their e-mail, and says Free has no end", async () => {
    const { panel } = await openPanel(adminUser({ identity: null, email: "lucas@example.com" }));

    expect(panel).toHaveAccessibleName("Plan of lucas@example.com");
    expect(panel).toHaveTextContent("Today: Free.");
    expect(within(panel).getByRole("radio", { name: "Free" })).toBeChecked();
    expect(within(panel).queryByLabelText("Until")).not.toBeInTheDocument();
  });

  it("sends nothing and closes on Cancel", async () => {
    const { panel, served } = await openPanel(adminUser(PREMIUM_MARTIN));

    fireEvent.click(within(panel).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(served.puts).toEqual([]);
  });

  it("asks a paid plan for its date: Save is off with none", async () => {
    const { panel } = await openPanel(adminUser({ identity: null }));

    fireEvent.click(within(panel).getByRole("radio", { name: "Pro" }));

    expect(within(panel).getByLabelText("Until")).toHaveValue("");
    expect(within(panel).getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("marks a date that is today or has passed in the loss colour, says why, and cannot save it", async () => {
    const { panel } = await openPanel(adminUser({ identity: null }));
    fireEvent.click(within(panel).getByRole("radio", { name: "Pro" }));
    const until = within(panel).getByLabelText("Until");

    fireEvent.change(until, { target: { value: "2026-11-20" } });
    expect(until).toHaveClass("border-loss");
    expect(until).toHaveAttribute("aria-invalid", "true");
    expect(within(panel).getByText("The date has to be after today.")).toHaveClass("text-loss");
    expect(within(panel).getByRole("button", { name: "Save" })).toBeDisabled();

    fireEvent.change(until, { target: { value: "2026-11-26" } });
    expect(within(panel).getByRole("button", { name: "Save" })).toBeDisabled();

    fireEvent.change(until, { target: { value: "2026-11-27" } });
    expect(until).not.toHaveClass("border-loss");
    expect(within(panel).queryByText("The date has to be after today.")).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("counts +1 month and +1 year from the date in force while the plan runs, never adding up", async () => {
    const { panel } = await openPanel(adminUser(PREMIUM_MARTIN));
    const until = within(panel).getByLabelText("Until");

    fireEvent.click(within(panel).getByRole("button", { name: "+1 year" }));
    expect(until).toHaveValue("2027-12-14");
    expect(panel).toHaveTextContent("Counted from Dec 14, 2026, the date in force.");

    fireEvent.click(within(panel).getByRole("button", { name: "+1 month" }));
    expect(until).toHaveValue("2027-01-14");
  });

  it("counts them from today when the plan is Free, and from today when its date has passed", async () => {
    const free = await openPanel(adminUser({ identity: null }));
    fireEvent.click(within(free.panel).getByRole("radio", { name: "Pro" }));
    fireEvent.click(within(free.panel).getByRole("button", { name: "+1 month" }));
    expect(within(free.panel).getByLabelText("Until")).toHaveValue("2026-12-26");
    expect(free.panel).toHaveTextContent("Counted from today.");
    fireEvent.click(within(free.panel).getByRole("button", { name: "+1 year" }));
    expect(within(free.panel).getByLabelText("Until")).toHaveValue("2027-11-26");
  });

  it("counts them from today for a plan whose date has passed", async () => {
    const { panel } = await openPanel(adminUser({ plan: "PRO", plan_until: "2026-11-01T00:00:00Z", plan_in_force: "FREE" }));
    fireEvent.click(within(panel).getByRole("radio", { name: "Pro" }));

    fireEvent.click(within(panel).getByRole("button", { name: "+1 month" }));

    expect(within(panel).getByLabelText("Until")).toHaveValue("2026-12-26");
    expect(panel).toHaveTextContent("Counted from today.");
  });

  it("ends a month at the month's end: Jan 31 plus a month is Feb 28", async () => {
    const { panel } = await openPanel(adminUser({ plan: "PRO", plan_until: "2027-01-31T00:00:00Z" }));

    fireEvent.click(within(panel).getByRole("button", { name: "+1 month" }));

    expect(within(panel).getByLabelText("Until")).toHaveValue("2027-02-28");
  });

  it("sends the plan and the date as an instant with its zone, then reads the list and the seats again", async () => {
    const served = serve([adminUser(PREMIUM_MARTIN)]);
    const { panel } = await openPanel(adminUser(PREMIUM_MARTIN), served);
    const usersBefore = served.userGets();
    const seatsBefore = served.seatGets();
    fireEvent.click(within(panel).getByRole("radio", { name: "Pro" }));
    fireEvent.change(within(panel).getByLabelText("Until"), { target: { value: "2027-01-05" } });

    fireEvent.click(within(panel).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(served.puts).toEqual([
      {
        url: expect.stringMatching(/\/api\/admin\/users\/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa\/plan$/) as string,
        // The plan runs through the whole day it names, the day the table shows (in UTC, as every day here).
        body: { plan: "PRO", until: "2027-01-05T23:59:59Z" },
      },
    ]);
    await waitFor(() => expect(served.userGets()).toBeGreaterThan(usersBefore));
    expect(served.seatGets()).toBeGreaterThan(seatsBefore);
  });

  it("sends Free with no date, and says first what stops opening, by the server's own limits", async () => {
    const served = serve([adminUser(PREMIUM_MARTIN)], seatSurvey({ free_limits: { strategies: 3, subscriptions: 4 } }));
    const { panel } = await openPanel(adminUser(PREMIUM_MARTIN), served);

    fireEvent.click(within(panel).getByRole("radio", { name: "Free" }));

    expect(within(panel).queryByLabelText("Until")).not.toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "+1 month" })).not.toBeInTheDocument();
    expect(panel).toHaveTextContent(
      "Moves to Free now, with no date. Whatever goes past 3 strategies and 4 subscriptions stops opening positions, the newest first; its closes keep running. Every change is recorded.",
    );

    fireEvent.click(within(panel).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(served.puts).toHaveLength(1));
    expect(served.puts[0]?.body).toEqual({ plan: "FREE", until: null });
  });

  it("names no numbers for Free when the server's limits could not be read", async () => {
    const served = serve([adminUser(PREMIUM_MARTIN)], "fail");
    const { panel } = await openPanel(adminUser(PREMIUM_MARTIN), served);

    fireEvent.click(within(panel).getByRole("radio", { name: "Free" }));

    expect(panel).toHaveTextContent(
      "Moves to Free now, with no date. Whatever goes past Free's limits stops opening positions, the newest first; its closes keep running. Every change is recorded.",
    );
  });

  it.each([
    [422, "PLAN_NEEDS_AN_END_DATE", "A paid plan needs an end date."],
    [422, "PLAN_END_DATE_PASSED", "The date has to be after today."],
    [422, "FREE_HAS_NO_END_DATE", "Free has no end date."],
    [404, "USER_NOT_FOUND", "That user no longer exists."],
    [500, "SOMETHING_ELSE", "The plan could not be changed."],
  ])("says a %s refusal (%s) in words and keeps the panel open", async (status, error, words) => {
    const served = serve([adminUser(PREMIUM_MARTIN)], seatSurvey(), () => jsonResponse({ detail: { error } }, status));
    const { panel } = await openPanel(adminUser(PREMIUM_MARTIN), served);

    fireEvent.click(within(panel).getByRole("button", { name: "Save" }));

    expect(await within(panel).findByRole("status")).toHaveTextContent(words);
    expect(screen.getByRole("dialog")).toBe(panel);
  });

  it("speaks Spanish with its own words", async () => {
    await i18n.changeLanguage("es");
    const { panel } = await openPanel(adminUser(PREMIUM_MARTIN));

    expect(panel).toHaveTextContent("Plan de Martín Ibarra");
    expect(panel).toHaveTextContent("Hoy: Premium hasta el 14 dic 2026.");
    expect(within(panel).getByLabelText("Hasta")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "+1 mes" })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "+1 año" })).toBeInTheDocument();
    expect(panel).toHaveTextContent("Se cuenta desde el 14 dic 2026, la fecha en curso. Cada cambio queda registrado.");
    fireEvent.click(within(panel).getByRole("radio", { name: "Free" }));
    expect(panel).toHaveTextContent(
      "Pasa a Free ahora, sin fecha. Lo que exceda 2 estrategias y 2 suscripciones deja de abrir posiciones, empezando por lo más nuevo; sus cierres siguen. Cada cambio queda registrado.",
    );
    expect(within(panel).getByRole("button", { name: "Cancelar" })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Guardar" })).toBeInTheDocument();
  });
});
