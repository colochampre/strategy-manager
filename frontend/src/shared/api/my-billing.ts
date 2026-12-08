import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { Plan } from "@/shared/api/admin-users";
import { ApiError, apiFetch } from "@/shared/api/client";
import { MY_PLAN_KEY } from "@/shared/api/my-plan";
import { parseDecimal } from "@/shared/lib/amount-text";

export type Period = "MONTH" | "YEAR";
export type Network = "TRON" | "BSC";
export type EntryKind = "PAYMENT" | "PURCHASE" | "MOVE_UP" | "RENEWAL_NOT_DONE";
/** The plans that can be bought: Free is not sold. */
export type PaidPlan = "PRO" | "PREMIUM";

export interface PlanLimit {
  strategies: number;
  subscriptions: number;
}

/** The purchase left armed: bought once a credited payment covers it. `price` and `missing` are USDT decimals. */
export interface ArmedPurchase {
  plan: PaidPlan;
  period: Period;
  price: string;
  missing: string;
}

/** What moving up would leave: the plan and the date, with nothing charged. */
export interface MoveUpPreview {
  plan: Plan;
  until: string;
}

/** One row of the ledger, newest first. A payment alone carries a network and a transaction. */
export interface BillingEntry {
  kind: EntryKind;
  amount: string;
  balance_after: string;
  plan: Plan | null;
  period: Period | null;
  plan_until_after: string | null;
  network: string | null;
  tx_id: string | null;
  created_at: string;
}

export interface DepositAddress {
  network: Network;
  address: string;
}

/**
 * `GET /api/me/billing` (paid-plans PP.5a, PP.5e). Money travels as decimal strings and is only ever formatted here,
 * never added up. The server says everything: the panel computes no price, limit or date of a plan.
 */
export interface MyBilling {
  balance: string;
  prices: Record<PaidPlan, Record<Period, string>>;
  limits: Record<Plan, PlanLimit>;
  auto_renew: boolean;
  renewal_period: Period;
  /** The lower plan the next renewal buys; `null` means the plan in force. */
  renewal_plan: Plan | null;
  armed: ArmedPurchase | null;
  last_purchase_period: Period | null;
  move_up: MoveUpPreview | null;
  entries: BillingEntry[];
  deposit_addresses: DepositAddress[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPlan(value: unknown): value is Plan {
  return value === "FREE" || value === "PRO" || value === "PREMIUM";
}

function isPaidPlan(value: unknown): value is PaidPlan {
  return value === "PRO" || value === "PREMIUM";
}

function isPeriod(value: unknown): value is Period {
  return value === "MONTH" || value === "YEAR";
}

function isNetwork(value: unknown): value is Network {
  return value === "TRON" || value === "BSC";
}

function isMoney(value: unknown): value is string {
  return typeof value === "string" && parseDecimal(value) !== null;
}

function isTextOrNull(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isLimit(value: unknown): value is PlanLimit {
  return (
    isRecord(value) &&
    typeof value.strategies === "number" &&
    Number.isInteger(value.strategies) &&
    typeof value.subscriptions === "number" &&
    Number.isInteger(value.subscriptions)
  );
}

function isArmed(value: unknown): value is ArmedPurchase {
  return isRecord(value) && isPaidPlan(value.plan) && isPeriod(value.period) && isMoney(value.price) && isMoney(value.missing);
}

function isEntry(value: unknown): value is BillingEntry {
  return (
    isRecord(value) &&
    (value.kind === "PAYMENT" || value.kind === "PURCHASE" || value.kind === "MOVE_UP" || value.kind === "RENEWAL_NOT_DONE") &&
    isMoney(value.amount) &&
    isMoney(value.balance_after) &&
    (value.plan === null || isPlan(value.plan)) &&
    (value.period === null || isPeriod(value.period)) &&
    isTextOrNull(value.plan_until_after) &&
    isTextOrNull(value.network) &&
    isTextOrNull(value.tx_id) &&
    typeof value.created_at === "string"
  );
}

function isAddress(value: unknown): value is DepositAddress {
  return isRecord(value) && isNetwork(value.network) && typeof value.address === "string" && value.address !== "";
}

function isPrices(value: unknown): value is MyBilling["prices"] {
  if (!isRecord(value)) return false;
  return (["PRO", "PREMIUM"] as const).every((plan) => {
    const each = value[plan];
    return isRecord(each) && isMoney(each.MONTH) && isMoney(each.YEAR);
  });
}

function isLimits(value: unknown): value is MyBilling["limits"] {
  return isRecord(value) && (["FREE", "PRO", "PREMIUM"] as const).every((plan) => isLimit(value[plan]));
}

function isMyBilling(value: unknown): value is MyBilling {
  if (!isRecord(value)) return false;
  return (
    isMoney(value.balance) &&
    isPrices(value.prices) &&
    isLimits(value.limits) &&
    typeof value.auto_renew === "boolean" &&
    isPeriod(value.renewal_period) &&
    (value.renewal_plan === null || isPlan(value.renewal_plan)) &&
    (value.armed === null || isArmed(value.armed)) &&
    (value.last_purchase_period === null || isPeriod(value.last_purchase_period)) &&
    (value.move_up === null ||
      (isRecord(value.move_up) && isPlan(value.move_up.plan) && typeof value.move_up.until === "string")) &&
    Array.isArray(value.entries) &&
    value.entries.every(isEntry) &&
    Array.isArray(value.deposit_addresses) &&
    value.deposit_addresses.every(isAddress)
  );
}

/** `GET /api/me/billing`. A body that is not a balance is an error: a guessed one would show money that is not there. */
export async function fetchMyBilling(): Promise<MyBilling> {
  const body = await apiFetch<unknown>("/me/billing");
  if (!isMyBilling(body)) {
    throw new ApiError(200, { detail: "Unexpected response shape from GET /me/billing" });
  }
  return body;
}

export const MY_BILLING_KEY = ["my-billing"];

export function useMyBilling() {
  return useQuery({ queryKey: MY_BILLING_KEY, queryFn: fetchMyBilling });
}

/**
 * What a write came to. A refusal is answered by its code (`PLAN_IS_FREE`, `NETWORK_NOT_CONFIGURED`...), never by its
 * wording, so the control that caused it can say it in the reader's language. Anything else, a lost connection or a
 * body that is not a refusal, is a plain failure.
 */
export type Outcome<T> = { kind: "done"; value: T } | { kind: "refused"; code: string } | { kind: "failed" };

async function attempt<T>(call: () => Promise<T>): Promise<Outcome<T>> {
  try {
    return { kind: "done", value: await call() };
  } catch (error) {
    if (error instanceof ApiError && error.status === 409 && error.code !== undefined) {
      return { kind: "refused", code: error.code };
    }
    return { kind: "failed" };
  }
}

const JSON_HEADERS = { "Content-Type": "application/json" };

function isDepositAddress(value: unknown): value is DepositAddress {
  return isAddress(value);
}

/** `POST /api/me/billing/deposit-address`: the user's own address on a network, assigned the first time it is asked. */
export function assignDepositAddress(network: Network): Promise<Outcome<DepositAddress>> {
  return attempt(async () => {
    const body = await apiFetch<unknown>("/me/billing/deposit-address", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ network }),
    });
    if (!isDepositAddress(body)) throw new Error("Unexpected response shape from POST /me/billing/deposit-address");
    return body;
  });
}

export interface PurchaseResult {
  bought: boolean;
  missing: string;
}

/** `POST /api/me/billing/purchase`: bought at once when the balance covers it, otherwise armed with what is missing. */
export function purchase(plan: PaidPlan, period: Period): Promise<Outcome<PurchaseResult>> {
  return attempt(async () => {
    const body = await apiFetch<unknown>("/me/billing/purchase", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ plan, period }),
    });
    if (!isRecord(body) || typeof body.bought !== "boolean" || !isMoney(body.missing)) {
      throw new Error("Unexpected response shape from POST /me/billing/purchase");
    }
    return { bought: body.bought, missing: body.missing };
  });
}

/** `DELETE /api/me/billing/purchase`: cancels the armed purchase, if there is one. */
export function cancelPurchase(): Promise<Outcome<null>> {
  return attempt(async () => {
    await apiFetch<unknown>("/me/billing/purchase", { method: "DELETE" });
    return null;
  });
}

export interface MoveUpResult {
  plan: Plan;
  plan_until: string;
}

/** `POST /api/me/billing/move-up`: to a higher plan at once, converting the time left and charging nothing. */
export function moveUp(plan: PaidPlan): Promise<Outcome<MoveUpResult>> {
  return attempt(async () => {
    const body = await apiFetch<unknown>("/me/billing/move-up", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ plan }),
    });
    if (!isRecord(body) || !isPlan(body.plan) || typeof body.plan_until !== "string") {
      throw new Error("Unexpected response shape from POST /me/billing/move-up");
    }
    return { plan: body.plan, plan_until: body.plan_until };
  });
}

export interface Renewal {
  auto_renew: boolean;
  period: Period;
  /** The lower plan the next renewal buys; `null` means the plan in force. */
  renewal_plan: Plan | null;
}

/** `PUT /api/me/billing/renewal`: turns the renewal on or off, and sets its period and the lower plan it buys. */
export function saveRenewal(renewal: Renewal): Promise<Outcome<null>> {
  return attempt(async () => {
    await apiFetch<unknown>("/me/billing/renewal", {
      method: "PUT",
      headers: JSON_HEADERS,
      body: JSON.stringify(renewal),
    });
    return null;
  });
}

/**
 * Every write reads the balance again whatever the answer, so what the page shows is the server's state: a refusal
 * says the state moved under the control. The plan is read again too where the plan itself can change.
 */
function useWrite<Input, Result>(call: (input: Input) => Promise<Outcome<Result>>, changesThePlan: boolean) {
  const queryClient = useQueryClient();
  return useMutation<Outcome<Result>, Error, Input>({
    mutationFn: call,
    onSettled: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: MY_BILLING_KEY }),
        ...(changesThePlan ? [queryClient.invalidateQueries({ queryKey: MY_PLAN_KEY })] : []),
      ]);
    },
  });
}

export const useDepositAddress = () => useWrite(assignDepositAddress, false);
export const usePurchase = () => useWrite((input: { plan: PaidPlan; period: Period }) => purchase(input.plan, input.period), true);
export const useCancelPurchase = () => useWrite(() => cancelPurchase(), false);
export const useMoveUp = () => useWrite(moveUp, true);
export const useSaveRenewal = () => useWrite(saveRenewal, false);
