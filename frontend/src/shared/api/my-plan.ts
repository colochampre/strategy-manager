import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { Plan } from "@/shared/api/admin-users";
import { ApiError, apiFetch } from "@/shared/api/client";

/** One of the user's own strategies as the choice dialog lists it; `kept` is what the dialog opens marked. */
export interface PlanStrategy {
  id: string;
  name: string;
  since: string;
  open_positions: number;
  kept: boolean;
}

/** One of the user's own subscriptions to another author's strategy, as the choice dialog lists it. */
export interface PlanSubscription {
  id: string;
  strategy_name: string;
  author_name: string | null;
  since: string;
  open_positions: number;
  kept: boolean;
}

/** What the plan the user falls back to allows, and how much they hold active today. */
export interface PlanCounts {
  strategies: number;
  subscriptions: number;
}

/**
 * `GET /api/me/plan` (paid-plans PP.4). The server says everything, the panel computes no plan rule: `grace_until` is
 * non-null only while the plan is in its grace, and then the notice shows; `unlimited` is the admin, who never sees one.
 */
export interface MyPlan {
  plan: Plan;
  plan_until: string | null;
  grace_until: string | null;
  unlimited: boolean;
  falls_back_to: ({ plan: Plan } & PlanCounts) | null;
  active: PlanCounts;
  /** Whether the user has saved a choice for the plan date in force. */
  choice_made: boolean;
  strategies: PlanStrategy[];
  subscriptions: PlanSubscription[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPlan(value: unknown): value is Plan {
  return value === "FREE" || value === "PRO" || value === "PREMIUM";
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isTextOrNull(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isCounts(value: unknown): value is PlanCounts {
  return isRecord(value) && isCount(value.strategies) && isCount(value.subscriptions);
}

function isPlanStrategy(value: unknown): value is PlanStrategy {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    typeof value.since === "string" &&
    isCount(value.open_positions) &&
    typeof value.kept === "boolean"
  );
}

function isPlanSubscription(value: unknown): value is PlanSubscription {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.strategy_name === "string" &&
    isTextOrNull(value.author_name) &&
    typeof value.since === "string" &&
    isCount(value.open_positions) &&
    typeof value.kept === "boolean"
  );
}

function isMyPlan(value: unknown): value is MyPlan {
  if (!isRecord(value)) return false;
  return (
    isPlan(value.plan) &&
    isTextOrNull(value.plan_until) &&
    isTextOrNull(value.grace_until) &&
    typeof value.unlimited === "boolean" &&
    (value.falls_back_to === null || (isRecord(value.falls_back_to) && isPlan(value.falls_back_to.plan) && isCounts(value.falls_back_to))) &&
    isCounts(value.active) &&
    typeof value.choice_made === "boolean" &&
    Array.isArray(value.strategies) &&
    value.strategies.every(isPlanStrategy) &&
    Array.isArray(value.subscriptions) &&
    value.subscriptions.every(isPlanSubscription)
  );
}

/** `GET /api/me/plan`. A body that is not a plan is an error: a missing notice would say there is no grace. */
export async function fetchMyPlan(): Promise<MyPlan> {
  const body = await apiFetch<unknown>("/me/plan");
  if (!isMyPlan(body)) {
    throw new ApiError(200, { detail: "Unexpected response shape from GET /me/plan" });
  }
  return body;
}

export const MY_PLAN_KEY = ["my-plan"];

export function useMyPlan() {
  return useQuery({ queryKey: MY_PLAN_KEY, queryFn: fetchMyPlan });
}

export type SaveChoiceResult =
  | { kind: "saved" }
  | { kind: "notInGrace" }
  | { kind: "notActive" }
  | { kind: "overTheLimit" }
  | { kind: "unknown" };

export interface Choice {
  strategies: string[];
  subscriptions: string[];
}

/**
 * `PUT /api/me/plan/choice`: what stays active when the grace ends. A refusal is answered by its code, never its
 * wording: the grace is over, something chosen is no longer active, or more was chosen than the plan allows.
 */
export async function saveChoice(choice: Choice): Promise<SaveChoiceResult> {
  try {
    await apiFetch<unknown>("/me/plan/choice", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(choice),
    });
    return { kind: "saved" };
  } catch (error) {
    if (!(error instanceof ApiError)) return { kind: "unknown" };
    if (error.status === 409 && error.code === "NOT_IN_GRACE") return { kind: "notInGrace" };
    if (error.status === 422 && error.code === "CHOICE_NOT_ACTIVE") return { kind: "notActive" };
    if (error.status === 422 && error.code === "CHOICE_OVER_THE_LIMIT") return { kind: "overTheLimit" };
    return { kind: "unknown" };
  }
}

/**
 * The choice as a mutation. The plan and both lists are read again whatever the answer, so what the page shows is the
 * server's state: a refusal says the state moved under the dialog (the grace ended, a strategy was disabled).
 */
export function useSaveChoice() {
  const queryClient = useQueryClient();
  return useMutation<SaveChoiceResult, Error, Choice>({
    mutationFn: saveChoice,
    onSettled: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: MY_PLAN_KEY }),
        queryClient.invalidateQueries({ queryKey: ["strategies"] }),
        queryClient.invalidateQueries({ queryKey: ["subscriptions", "held"] }),
      ]);
    },
  });
}
