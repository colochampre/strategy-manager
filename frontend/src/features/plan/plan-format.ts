import type { Plan } from "@/shared/api/admin-users";
import type { Network, Period } from "@/shared/api/my-billing";
import { amountText, parseDecimal } from "@/shared/lib/amount-text";

export const DAY_MS = 86_400_000;

/** A plan's name under `users.plan.*`. */
export const PLAN_NAME_KEY: Record<Plan, string> = {
  FREE: "users.plan.free",
  PRO: "users.plan.pro",
  PREMIUM: "users.plan.premium",
};

/** Higher is more: Free < Pro < Premium. */
export const PLAN_RANK: Record<Plan, number> = { FREE: 0, PRO: 1, PREMIUM: 2 };

/** A USDT amount the server sent as a decimal string, in the reader's language and with two decimals. */
export function usdt(value: string, locale: string, signed = false): string {
  return amountText(parseDecimal(value) ?? 0, "USDT", locale, signed);
}

/** The amount as the exchange takes it when it is typed or pasted: a dot and two decimals, whatever the language. */
export function usdtToCopy(value: string): string {
  return (parseDecimal(value) ?? 0).toFixed(2);
}

/**
 * What is missing, rounded UP to the next cent: a balance can hold more than two decimals (a short payment on TRON
 * carries six), and an amount rounded down would arrive short and leave the purchase armed. Worked on the decimal
 * string, since a float's `* 100` drifts (4.87 * 100 is 487.00000000000006).
 */
export function centsUp(value: string): string {
  const match = /^(\d+)(?:\.(\d*))?$/.exec(value.trim());
  if (match === null) return value;
  const fraction = match[2] ?? "";
  const cents = BigInt(match[1] ?? "0") * 100n + BigInt(fraction.slice(0, 2).padEnd(2, "0"));
  const rest = /[1-9]/.test(fraction.slice(2)) ? 1n : 0n;
  const total = cents + rest;
  return `${total / 100n}.${(total % 100n).toString().padStart(2, "0")}`;
}

/** A UTC calendar day as `YYYY-MM-DD`: the day boundary the whole panel uses. */
export function dayOf(instant: Date | string | number): string {
  return new Date(instant).toISOString().slice(0, 10);
}

/** Whole calendar days from one UTC day to another (a plan date is the last second of its day). */
export function daysBetween(from: Date | string | number, to: Date | string | number): number {
  return Math.round((Date.parse(`${dayOf(to)}T00:00:00Z`) - Date.parse(`${dayOf(from)}T00:00:00Z`)) / DAY_MS);
}

/** The last second of a UTC day: how a plan date is written. */
export function endOfDay(day: string): string {
  return `${day}T23:59:59Z`;
}

/**
 * A plan date plus a period, as the server counts it (D20): calendar months, the day clamped to the target month's
 * last, and the last second of that day. The panel only ever shows this date, it never sends it.
 */
export function addPeriod(instant: Date | string | number, period: Period): string {
  const [year = 0, month = 1, date = 1] = dayOf(instant).split("-").map(Number);
  const months = period === "YEAR" ? 12 : 1;
  const target = new Date(Date.UTC(year, month - 1 + months, 1));
  const last = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
  target.setUTCDate(Math.min(date, last));
  return endOfDay(dayOf(target));
}

/** The instant after a plan date: the first second of the day that follows it. */
export function dayAfter(instant: string): string {
  return new Date(Date.parse(instant) + 1000).toISOString();
}

/** A network's code under `plan.network.*`; any other text is shown as it came. */
export function isNetwork(value: string | null): value is Network {
  return value === "TRON" || value === "BSC";
}

/** Where a transaction is read: the network's own explorer. */
export function explorerUrl(network: Network, hash: string): string {
  return network === "TRON" ? `https://tronscan.org/#/transaction/${hash}` : `https://bscscan.com/tx/${hash}`;
}

/** BNB Chain's ledger id is `<hash>:<log index>`: the hash is what an explorer knows. */
export function hashOf(txId: string): string {
  return txId.split(":")[0] ?? txId;
}

/** `a91f0c…e83c07`: the head and the tail of a hash, which are what is compared by eye. */
export function shortHash(hash: string): string {
  const head = hash.startsWith("0x") ? 8 : 6;
  return hash.length <= head + 8 ? hash : `${hash.slice(0, head)}…${hash.slice(-6)}`;
}
