import type { TFunction } from "i18next";

import { daysUntil, dayText, localToday } from "@/features/guide/dates";

/** From this many days left (and on the day itself) the date is written in amber: the author has to renew the alert. */
export const SOON_DAYS = 7;

/**
 * Where a TradingView alert's date stands: no date, more than a week away, within a week (today included), or past
 * (the strategy then receives no signals).
 */
export type ExpiryState = "none" | "later" | "soon" | "late";

export interface AlertExpiry {
  state: ExpiryState;
  /** The date as the short text of the reader's language ("1 dic 2026"); null with no date. */
  date: string | null;
  /** Whole days from the viewer's own calendar day to the date: negative once it has passed; null with no date. */
  days: number | null;
}

/**
 * Reads the day the author loaded (`YYYY-MM-DD`, or none) against the viewer's own calendar date. A value that is
 * not a real day reads as no date, as the notice does.
 */
export function readAlertExpiry(day: string | null | undefined, locale: string, today: string = localToday()): AlertExpiry {
  const date = day === null || day === undefined ? null : dayText(day, locale);
  const days = date === null || day === null || day === undefined ? null : daysUntil(day, today);
  if (date === null || days === null) return { state: "none", date: null, days: null };
  if (days < 0) return { state: "late", date, days };
  return { state: days <= SOON_DAYS ? "soon" : "later", date, days };
}

/**
 * The tones of the expiry, written once (ex12, ex13, ex19; L18). Amber says the author must act soon and red says the
 * strategy receives no signals, so red always sits beside its words; the gain tone invites loading a date.
 * Every amber class of the expiry is in this file, which the amber allow-list names.
 */
export const EXPIRY_CELL_TONE: Readonly<Record<ExpiryState, string>> = {
  none: "text-gain",
  later: "text-ink-2",
  soon: "text-decision",
  late: "text-loss",
};

/** The state line's words: ink-2 until the date is a week away, amber from then, red once it has passed. */
export const EXPIRY_LINE_TONE: Readonly<Record<ExpiryState, string>> = {
  none: "text-ink-2",
  later: "text-ink-2",
  soon: "text-decision",
  late: "text-loss",
};

/** The webhook button's border and text: untouched (the gain outline) until the date is within a week. */
export const EXPIRY_BUTTON_TONE: Readonly<Record<ExpiryState, string>> = {
  none: "",
  later: "",
  soon: "border-decision text-decision hover:bg-decision/10",
  late: "border-loss text-loss hover:bg-loss/10",
};

/** What the Expiry cell writes: the date; "Expired" once it has passed; "Load" with none. */
export function cellText(t: TFunction, expiry: AlertExpiry): string {
  if (expiry.state === "none") return t("strategies.expiry.load");
  if (expiry.state === "late") return t("strategies.expiry.expired");
  return expiry.date ?? "";
}

/** The cell's tooltip: what the date means, and that a click changes it. */
export function cellTip(t: TFunction, expiry: AlertExpiry): string {
  const { state, date, days } = expiry;
  if (state === "none" || days === null) return t("strategies.expiry.tipNone");
  if (state === "late") return t("strategies.expiry.tipLate", { date, count: -days });
  if (days === 0) return t("strategies.expiry.tipToday");
  if (state === "soon") return t("strategies.expiry.tipSoon", { count: days });
  return t("strategies.expiry.tipLater", { date, count: days });
}

/** The state line of the date's editors ("Expires in 5 days."); the renewal and notice sentence follows it. */
export function stateText(t: TFunction, expiry: AlertExpiry): string {
  const { state, days } = expiry;
  if (state === "none" || days === null) return t("strategies.expiry.stateNone");
  if (state === "late") return t("strategies.expiry.stateLate", { count: -days });
  if (days === 0) return t("strategies.expiry.stateToday");
  return t("strategies.expiry.stateIn", { count: days });
}

/**
 * The strategy page's webhook button: its ordinary words with no date or more than a week to go; the alert's
 * state within a week, and once it has passed.
 */
export function webhookButtonText(t: TFunction, expiry: AlertExpiry): string {
  const { state, days } = expiry;
  if (state === "late") return t("strategies.expiry.buttonLate");
  if (state === "soon" && days !== null) {
    return days === 0 ? t("strategies.expiry.buttonToday") : t("strategies.expiry.buttonSoon", { count: days });
  }
  return t("strategies.webhook.open");
}

/** The webhook button's tooltip, which gives the date; none while the button says nothing of the alert. */
export function webhookButtonTip(t: TFunction, expiry: AlertExpiry): string | undefined {
  if (expiry.state === "late") return t("strategies.expiry.buttonTipLate", { date: expiry.date });
  if (expiry.state === "soon") return t("strategies.expiry.buttonTipSoon", { date: expiry.date });
  return undefined;
}
