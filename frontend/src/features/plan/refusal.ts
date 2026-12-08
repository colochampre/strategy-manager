import type { Outcome } from "@/shared/api/my-billing";

/** The refusals the Plan view words, each under `plan.refused.*`; a code the panel does not know says `unknown`. */
const KNOWN = [
  "PLAN_IS_FREE",
  "DOWNGRADE_APPLIES_AT_PERIOD_END",
  "PLAN_NOT_RUNNING",
  "NOT_A_MOVE_UP",
  "MOVE_UP_APPLIES_AT_ONCE",
  "NETWORK_NOT_CONFIGURED",
] as const;

/**
 * The key, under `plan.refused`, of what a write came to, or `null` while there is nothing to say: a refusal says its
 * own code (the kind decides, never the server's wording), a failure of the request says `unknown`. A write that threw
 * is a failure too.
 */
export function refusalKey(outcome: Outcome<unknown> | undefined, threw: boolean): string | null {
  if (threw) return "unknown";
  if (outcome === undefined || outcome.kind === "done") return null;
  if (outcome.kind === "failed") return "unknown";
  return (KNOWN as readonly string[]).includes(outcome.code) ? outcome.code : "unknown";
}
