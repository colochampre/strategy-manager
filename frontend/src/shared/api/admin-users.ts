import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiFetch } from "@/shared/api/client";
import type { Mode } from "@/shared/api/me";

/** What the user gave at sign-up, as the privacy policy says the admin sees it (public-site LS3). */
export interface AdminIdentity {
  first_name: string;
  last_name: string;
  cuit: string;
  country: string;
}

/**
 * One user as the admin sees them (decision 8): their state, and no amount and no performance. An exchange in
 * `exchanges_with_no_key` has an enabled pool and no active key, which is what the database can say of a degraded
 * one.
 */
export interface AdminUser {
  id: string;
  email: string;
  /** When the administrator suspended the account, or `null` while it is not suspended. */
  suspended_at: string | null;
  display_name: string | null;
  mode: Mode;
  exchanges_with_key: string[];
  exchanges_with_no_key: string[];
  subscriptions: number;
  open_positions: number;
  last_seen_at: string;
  /** `null` until the user signs up. */
  identity: AdminIdentity | null;
  /** The plan stored, and the instant it runs until (`null` for Free); a date that has passed means Free in force. */
  plan: Plan;
  plan_until: string | null;
  /** The plan the server counts the user under today, the 7 days of grace included: the panel computes no rule (PP.4). */
  plan_in_force: Plan;
  /** Until when the grace runs; `null` unless the plan is in its grace. */
  grace_until: string | null;
  /** What the last seat survey saw of the user, or `null` while no survey has run (paid-plans D8). */
  seat: UserSeat | null;
}

export type Plan = "FREE" | "PRO" | "PREMIUM";

/** Why a seat was lost: the margin job freed it, or it went without the job freeing it. */
export type SeatLostReason = "MARGIN" | "EXPIRED";

export interface UserSeat {
  held: boolean;
  lost_at: string | null;
  lost_reason: SeatLostReason | null;
}

function isPlan(value: unknown): value is Plan {
  return value === "FREE" || value === "PRO" || value === "PREMIUM";
}

function isSeat(value: unknown): value is UserSeat {
  if (!isRecord(value)) return false;
  return (
    typeof value.held === "boolean" &&
    (value.lost_at === null || typeof value.lost_at === "string") &&
    (value.lost_reason === null || value.lost_reason === "MARGIN" || value.lost_reason === "EXPIRED")
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isCount(value: unknown): boolean {
  return Number.isInteger(value) && (value as number) >= 0;
}

function isTextList(value: unknown): boolean {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

function isIdentity(value: unknown): value is AdminIdentity {
  if (!isRecord(value)) return false;
  return (
    typeof value.first_name === "string" &&
    typeof value.last_name === "string" &&
    typeof value.cuit === "string" &&
    typeof value.country === "string"
  );
}

/** An `AdminUserBody`, field by field. A null name is a user who has not chosen one, so it is an answer; a missing one is not. */
function isAdminUser(value: unknown): value is AdminUser {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === "string" &&
    typeof value.email === "string" &&
    (value.suspended_at === null || typeof value.suspended_at === "string") &&
    (value.display_name === null || typeof value.display_name === "string") &&
    (value.mode === "LIVE" || value.mode === "SIMULATION") &&
    isTextList(value.exchanges_with_key) &&
    isTextList(value.exchanges_with_no_key) &&
    isCount(value.subscriptions) &&
    isCount(value.open_positions) &&
    typeof value.last_seen_at === "string" &&
    (value.identity === null || isIdentity(value.identity)) &&
    isPlan(value.plan) &&
    (value.plan_until === null || typeof value.plan_until === "string") &&
    isPlan(value.plan_in_force) &&
    (value.grace_until === null || typeof value.grace_until === "string") &&
    (value.seat === null || isSeat(value.seat))
  );
}

/** `GET /api/admin/users`. A body that is not a list of users is an error: an empty list would say nobody signed in. */
export async function fetchAdminUsers(): Promise<AdminUser[]> {
  const body = await apiFetch<unknown>("/admin/users");
  if (!Array.isArray(body) || !body.every(isAdminUser)) {
    throw new ApiError(200, { detail: "Unexpected response shape from GET /admin/users: expected a list" });
  }
  return body;
}

export type SetSuspensionResult =
  | { kind: "changed" }
  | { kind: "yourself" }
  | { kind: "notFound" }
  | { kind: "accountChanged" }
  | { kind: "unknown" };

/** `PUT /api/admin/users/{id}/suspension`: suspends or lifts, and answers a refusal by its code, never its wording. */
export async function setSuspension(id: string, suspended: boolean): Promise<SetSuspensionResult> {
  try {
    await apiFetch<unknown>(`/admin/users/${encodeURIComponent(id)}/suspension`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ suspended }),
    });
    return { kind: "changed" };
  } catch (error) {
    if (!(error instanceof ApiError)) return { kind: "unknown" };
    if (error.status === 409 && error.code === "CANNOT_SUSPEND_YOURSELF") return { kind: "yourself" };
    if (error.status === 404 && error.code === "USER_NOT_FOUND") return { kind: "notFound" };
    // A strategy or a seat appeared while the suspension took its locks: nothing was written.
    if (error.status === 409 && error.code === "ACCOUNT_CHANGED") return { kind: "accountChanged" };
    return { kind: "unknown" };
  }
}

/** The change as a mutation; the list is read again whatever the answer, so the row shows the server's state. */
export function useSetSuspension() {
  const queryClient = useQueryClient();
  return useMutation<SetSuspensionResult, Error, { id: string; suspended: boolean }>({
    mutationFn: ({ id, suspended }) => setSuspension(id, suspended),
    onSettled: async () => {
      await queryClient.invalidateQueries({ queryKey: ["admin-users"] });
    },
  });
}

export function useAdminUsers() {
  return useQuery({ queryKey: ["admin-users"], queryFn: fetchAdminUsers });
}

/** `GET /api/admin/users/seats`: the last seat survey, as the strip above the table draws it (paid-plans PP.2). */
export interface SeatSurvey {
  /** When the survey ran; `null` while none has, and then the strip is not drawn. */
  observed_at: string | null;
  limit: number;
  margin: number;
  held: number;
  held_by_plan: { ADMIN: number; PREMIUM: number; PRO: number; FREE: number };
  users_without_seat: number;
  /** The limits Free is held to, as the server's settings have them: what going back to Free stops past. */
  free_limits: { strategies: number; subscriptions: number };
}

function isSeatSurvey(value: unknown): value is SeatSurvey {
  if (!isRecord(value) || !isRecord(value.held_by_plan) || !isRecord(value.free_limits)) return false;
  const byPlan = value.held_by_plan;
  const free = value.free_limits;
  return (
    (value.observed_at === null || typeof value.observed_at === "string") &&
    isCount(value.limit) &&
    isCount(value.margin) &&
    isCount(value.held) &&
    isCount(byPlan.ADMIN) &&
    isCount(byPlan.PREMIUM) &&
    isCount(byPlan.PRO) &&
    isCount(byPlan.FREE) &&
    isCount(value.users_without_seat) &&
    isCount(free.strategies) &&
    isCount(free.subscriptions)
  );
}

export async function fetchSeatSurvey(): Promise<SeatSurvey> {
  const body = await apiFetch<unknown>("/admin/users/seats");
  if (!isSeatSurvey(body)) {
    throw new ApiError(200, { detail: "Unexpected response shape from GET /admin/users/seats" });
  }
  return body;
}

/** Under the users' key, so reading the users again reads the seats again: a plan moves both. */
export function useSeatSurvey() {
  return useQuery({ queryKey: ["admin-users", "seats"], queryFn: fetchSeatSurvey, retry: false });
}

export type AssignPlanResult =
  | { kind: "changed" }
  | { kind: "needsEndDate" }
  | { kind: "endDatePassed" }
  | { kind: "freeHasNoEndDate" }
  | { kind: "notFound" }
  | { kind: "unknown" };

/**
 * `PUT /api/admin/users/{id}/plan`: `until` is an ISO instant with its zone, `null` for Free. A refusal is answered
 * by its code, never its wording.
 */
export async function assignPlan(id: string, plan: Plan, until: string | null): Promise<AssignPlanResult> {
  try {
    await apiFetch<unknown>(`/admin/users/${encodeURIComponent(id)}/plan`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan, until }),
    });
    return { kind: "changed" };
  } catch (error) {
    if (!(error instanceof ApiError)) return { kind: "unknown" };
    if (error.status === 422 && error.code === "PLAN_NEEDS_AN_END_DATE") return { kind: "needsEndDate" };
    if (error.status === 422 && error.code === "PLAN_END_DATE_PASSED") return { kind: "endDatePassed" };
    if (error.status === 422 && error.code === "FREE_HAS_NO_END_DATE") return { kind: "freeHasNoEndDate" };
    if (error.status === 404 && error.code === "USER_NOT_FOUND") return { kind: "notFound" };
    return { kind: "unknown" };
  }
}

/** The change as a mutation; the users and the seats are read again whatever the answer, so the rows show the server's state. */
export function useAssignPlan() {
  const queryClient = useQueryClient();
  return useMutation<AssignPlanResult, Error, { id: string; plan: Plan; until: string | null }>({
    mutationFn: ({ id, plan, until }) => assignPlan(id, plan, until),
    onSettled: async () => {
      await queryClient.invalidateQueries({ queryKey: ["admin-users"] });
    },
  });
}
