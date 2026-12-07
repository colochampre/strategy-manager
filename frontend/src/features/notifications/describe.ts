import { ArrowLeftRight, CalendarClock, Gauge, Hourglass, Info, KeyRound, Shield, ShieldAlert, TriangleAlert, User, Wallet } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { TFunction, i18n as I18nInstance } from "i18next";

import { dayText } from "@/features/guide/dates";
import type { NotificationItem, NotificationKind } from "@/shared/api/notifications";
import { exchangeName } from "@/shared/exchanges/exchange-name";
import { amountText, parseDecimal, toneClass } from "@/shared/lib/amount-text";
import { dayText as instantDayText } from "@/shared/lib/day-text";
import { tableFigureText } from "@/shared/lib/figure-text";

/** One sentence of an item: an i18n key under `notifications.sentence` and what it interpolates. */
export interface SentencePart {
  key: string;
  values: Record<string, string>;
  /** The class of the result's figure, for the one part that carries a PnL. */
  pnlTone?: string;
}

export interface Description {
  icon: LucideIcon;
  /** The class of the icon when it is not the kind's own colour (the manual close's grey person). */
  iconTone: string | null;
  titleKey: string;
  titleValues: Record<string, string>;
  sentence: SentencePart[];
  /** Where the item sends the user to fix it, if anywhere. */
  link: { to: string; labelKey: string } | null;
}

const CLOSE_CAUSES: readonly string[] = [
  "SIGNAL",
  "MANUAL_CLOSE",
  "STOP_FIRED",
  "STOP_FAILED_CLOSED",
  "STRATEGY_STOPPED_CLOSED",
];

const REFUSAL_REASONS: readonly string[] = [
  "OPENING_REFUSED_LEVERAGE_CAP",
  "OPENING_REFUSED_ACCOUNT_SUSPENDED",
  "OPENING_REFUSED_AUTHOR_SUSPENDED",
  "OPENING_REFUSED_STRATEGY_OUT_OF_PLAN",
  "OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN",
  "EXCHANGE_KEY_READ_ONLY",
  "EXCHANGE_HAS_NO_KEY",
  "MARGIN_NOT_ISOLATED",
  "LEVERAGE_CONFLICT",
  "LEVERAGE_NOT_APPLIED",
  "OPPOSITE_POSITION_HELD",
  "SAME_SIDE_POSITION_HELD",
];

/** The reasons whose fix is a key: they link to where the keys are managed. */
const KEY_REASONS: readonly string[] = ["EXCHANGE_KEY_READ_ONLY", "EXCHANGE_HAS_NO_KEY"];

const CLOSE_ICONS: Readonly<Record<string, LucideIcon>> = {
  STOP_FIRED: Shield,
  STOP_FAILED_CLOSED: ShieldAlert,
  STRATEGY_STOPPED_CLOSED: ShieldAlert,
};

const KIND_ICONS: Readonly<Record<NotificationKind, LucideIcon>> = {
  OPERATION: ArrowLeftRight,
  SAFETY: Shield,
  NOTICE: KeyRound,
  DISCREPANCY: TriangleAlert,
};

/**
 * What an item says: its icon, title, sentence and link, from its event, its reason and its close cause. A value this
 * build does not know falls to a generic line (never a blank), and a missing field is written as a dash or a plain
 * word, never as "null".
 */
export function describeItem(item: NotificationItem, t: TFunction, i18n: I18nInstance, locale: string): Description {
  const dash = t("trades.noValue");
  const exchange = item.exchange === null ? t("notifications.unknownExchange") : exchangeName(t, i18n, item.exchange);
  const strategy = item.strategy_name ?? t("notifications.unknownStrategy");
  const pair = item.pair ?? dash;
  const side = item.side === null ? t("notifications.unknownSide") : t(`positions.table.sideWord.${item.side}`);
  const currency = item.currency ?? "";
  const figure = (value: string | null) => (value === null ? dash : (tableFigureText(value) ?? dash));
  const base = { icon: KIND_ICONS[item.kind], iconTone: null, link: null };

  if (item.event === "OPENED") {
    const values = { side, pair, exchange, entry: figure(item.entry_price), currency };
    const sentence: SentencePart[] =
      item.leverage === null
        ? [{ key: "OPENED", values }]
        : [{ key: "OPENED_LEVERAGE", values: { ...values, leverage: figure(item.leverage) } }];
    return {
      ...base,
      titleKey: "OPENED",
      titleValues: { strategy },
      sentence,
    };
  }

  if (item.event === "CLOSED") {
    const cause = item.close_cause !== null && CLOSE_CAUSES.includes(item.close_cause) ? item.close_cause : "SIGNAL";
    const sentence: SentencePart[] = [
      { key: `CLOSED_${cause}`, values: { side, pair, exchange, exit: figure(item.exit_price), currency } },
    ];
    const pnl = item.pnl === null ? null : parseDecimal(item.pnl);
    if (pnl !== null) {
      sentence.push({
        key: "result",
        values: { pnl: amountText(pnl, currency, locale, true), currency },
        pnlTone: toneClass(pnl),
      });
    }
    return {
      ...base,
      icon: cause === "MANUAL_CLOSE" ? User : (CLOSE_ICONS[cause] ?? base.icon),
      iconTone: cause === "MANUAL_CLOSE" ? "text-ink-3" : null,
      titleKey: `CLOSED_${cause}`,
      titleValues: { strategy },
      sentence,
    };
  }

  if (item.event === "OPENING_REFUSED") {
    const known = item.reason !== null && REFUSAL_REASONS.includes(item.reason);
    const detail = (name: string) => {
      const value = item.detail[name];
      return value === undefined ? dash : (tableFigureText(value) ?? value);
    };
    return {
      ...base,
      titleKey: "OPENING_REFUSED",
      titleValues: { strategy },
      sentence: [
        known && item.reason !== null
          ? {
              key: item.reason,
              values: { exchange, pair, requested: detail("requested_leverage"), max: detail("max_leverage") },
            }
          : { key: "openingRefused", values: {} },
      ],
      link:
        item.reason !== null && KEY_REASONS.includes(item.reason)
          ? { to: "/exchanges", labelKey: "nav.exchanges" }
          : null,
    };
  }

  // A seat lowered to the cap of its strategy's wider stop (RD.9): no market, no figure, only the two leverages.
  if (item.event === "LEVERAGE_LOWERED") {
    const leverage = (name: string) => {
      const value = item.detail[name];
      return value === undefined ? dash : (tableFigureText(value) ?? value);
    };
    return {
      ...base,
      icon: Gauge,
      titleKey: "LEVERAGE_LOWERED",
      titleValues: { strategy },
      sentence: [{ key: "LEVERAGE_LOWERED", values: { strategy, from: leverage("from"), to: leverage("to") } }],
    };
  }

  // The author's TradingView alert is about to stop sending signals (MT.1): a week before, and on the day. The date
  // is renewed on the strategy's own page (L18: the Expiry column and the webhook panel), so the link goes there.
  if (item.event === "ALERT_EXPIRING") {
    const key = item.detail.days_before === "0" ? "ALERT_EXPIRING_0" : "ALERT_EXPIRING_7";
    const expires = item.detail.expires_on;
    const date = (expires === undefined ? null : dayText(expires, locale)) ?? dash;
    return {
      ...base,
      icon: CalendarClock,
      titleKey: key,
      titleValues: {},
      sentence: [{ key, values: { strategy, date } }],
      link:
        item.strategy_id === null
          ? null
          : { to: `/strategies/${encodeURIComponent(item.strategy_id)}`, labelKey: "notifications.openStrategy" },
    };
  }

  // The plan the user paid for ran out (paid-plans PP.4, ex24): once when the 7 days of grace start and once a day
  // before they end. Both are read from the plan, not stored. What stops opening is on the day after the grace.
  if (item.event === "PLAN_GRACE_STARTED" || item.event === "PLAN_GRACE_ENDING") {
    const plan = item.detail.plan;
    const until = item.detail.grace_until;
    const planKey = plan === "PRO" ? "users.plan.pro" : plan === "PREMIUM" ? "users.plan.premium" : null;
    const graceEnds = until === undefined ? Number.NaN : Date.parse(until);
    if (planKey !== null && !Number.isNaN(graceEnds)) {
      const values = {
        plan: t(planKey),
        date: instantDayText(until ?? "", locale),
        stopsOn: instantDayText(new Date(graceEnds + 86_400_000).toISOString(), locale),
      };
      return {
        ...base,
        icon: Hourglass,
        titleKey: item.event,
        titleValues: values,
        sentence: [{ key: item.event, values }],
        link: { to: "/strategies/authored", labelKey: "nav.authored" },
      };
    }
  }

  // A payment arrived (paid-plans PP.5c, ex25): it bought the plan, it fell short of the purchase armed, or nothing was
  // armed and it stays in the balance. Read from the ledger at request time; the figures are USDT, the one currency.
  if (
    item.event === "PAYMENT_PURCHASED" ||
    item.event === "PAYMENT_SHORT" ||
    item.event === "PAYMENT_BALANCE"
  ) {
    const usdt = (name: string) => {
      const raw = item.detail[name];
      const value = raw === undefined ? null : parseDecimal(raw);
      return value === null ? null : amountText(value, "USDT", locale);
    };
    const network = item.detail.network === "TRON" || item.detail.network === "BSC" ? item.detail.network : null;
    const amount = usdt("amount");
    const balance = usdt("balance");
    const planKey = (plan: string | undefined) =>
      plan === "PRO" ? "users.plan.pro" : plan === "PREMIUM" ? "users.plan.premium" : null;
    const periodOf = (period: string | undefined) => (period === "MONTH" || period === "YEAR" ? period : null);
    if (network !== null && amount !== null && balance !== null) {
      const networkName = t(`notifications.paymentNetwork.${network}`);
      const common = { ...base, icon: Wallet };
      if (item.event === "PAYMENT_BALANCE") {
        const values = { amount, network: networkName, balance };
        return { ...common, titleKey: "PAYMENT_BALANCE", titleValues: values, sentence: [{ key: "PAYMENT_BALANCE", values }] };
      }
      const pk = planKey(item.detail.plan);
      const period = periodOf(item.detail.period);
      if (pk !== null && period !== null) {
        const plan = t(pk);
        if (item.event === "PAYMENT_SHORT") {
          const price = usdt("price");
          const missing = usdt("missing");
          if (price !== null && missing !== null) {
            const values = {
              amount,
              price,
              balance,
              missing,
              plan,
              period: t(`notifications.paymentPeriod.${period}`),
            };
            return { ...common, titleKey: "PAYMENT_SHORT", titleValues: values, sentence: [{ key: "PAYMENT_SHORT", values }] };
          }
        } else {
          const until = item.detail.plan_until;
          if (until !== undefined && !Number.isNaN(Date.parse(until))) {
            const values = {
              amount,
              network: networkName,
              balance,
              plan,
              extension: t(`notifications.paymentExtension.${period}`),
              until: instantDayText(until, locale),
            };
            return { ...common, titleKey: "PAYMENT_PURCHASED", titleValues: values, sentence: [{ key: "PAYMENT_PURCHASED", values }] };
          }
        }
      }
    }
  }

  // The renewal made the plan by itself, or could not (paid-plans PP.5d, D24, ex25). Read from the ledger rows the job
  // wrote, so the figures are the ones of that moment: the price drawn (or that the balance did not cover) and the
  // balance. A value this build cannot read falls through to the generic line.
  if (item.event === "PLAN_RENEWED" || item.event === "PLAN_NOT_RENEWED") {
    const usdt = (name: string) => {
      const raw = item.detail[name];
      const value = raw === undefined ? null : parseDecimal(raw);
      return value === null ? null : amountText(value, "USDT", locale);
    };
    const planKey =
      item.detail.plan === "PRO" ? "users.plan.pro" : item.detail.plan === "PREMIUM" ? "users.plan.premium" : null;
    const period = item.detail.period === "MONTH" || item.detail.period === "YEAR" ? item.detail.period : null;
    const dateName = item.event === "PLAN_RENEWED" ? "plan_until" : "grace_until";
    const date = item.detail[dateName];
    const price = usdt("price");
    const balance = usdt("balance");
    if (planKey !== null && period !== null && date !== undefined && !Number.isNaN(Date.parse(date)) && price !== null && balance !== null) {
      const values = {
        plan: t(planKey),
        period: t(`notifications.paymentPeriod.${period}`),
        price,
        balance,
        until: instantDayText(date, locale),
      };
      return {
        ...base,
        icon: Wallet,
        titleKey: item.event,
        titleValues: values,
        sentence: [{ key: item.event, values }],
      };
    }
  }

  // A position the user opened by hand on a market the system never touched for them (manual-trading MT.2): it
  // tells them nothing needs doing, so it has no link, and it wears the person icon the manual close wears.
  if (item.event === "MANUAL_POSITION") {
    return {
      ...base,
      icon: User,
      iconTone: "text-ink-3",
      titleKey: "MANUAL_POSITION",
      titleValues: { pair },
      sentence: [{ key: "MANUAL_POSITION", values: { exchange, pair } }],
    };
  }

  // A position reduced by hand on a market a strategy holds (MT.5b): the record stays above the exchange until the
  // user closes it there, which the sentence says. It wears the person icon of the other trades made by hand.
  if (item.event === "MANUAL_REDUCTION") {
    return {
      ...base,
      icon: User,
      iconTone: "text-ink-3",
      titleKey: "MANUAL_REDUCTION",
      titleValues: { pair },
      sentence: [{ key: "MANUAL_REDUCTION", values: { exchange, pair } }],
    };
  }

  // A position that does not match the record and may be the system's own fault (MT.5b). The admin was told as well;
  // the Discrepancies page is theirs, so the user gets no link.
  if (item.event === "VENUE_MISMATCH") {
    return {
      ...base,
      titleKey: "VENUE_MISMATCH",
      titleValues: { pair },
      sentence: [{ key: "VENUE_MISMATCH", values: { exchange, pair } }],
    };
  }

  // A position closed at the exchange outside the system, booked by reconciliation at an estimated price (MT.5a).
  if (item.event === "RECONCILED_CLOSE") {
    const sideWord = t(`notifications.positionSide.${item.side ?? "UNKNOWN"}`);
    return {
      ...base,
      icon: User,
      iconTone: "text-ink-3",
      titleKey: "RECONCILED_CLOSE",
      titleValues: { pair },
      sentence: [{ key: "RECONCILED_CLOSE", values: { side: sideWord, pair, price: figure(item.exit_price) } }],
    };
  }

  if (item.event === "DISCREPANCY") {
    const known = item.reason === "NO_MATCHING_ALLOCATION";
    return {
      ...base,
      titleKey: known ? "DISCREPANCY_NO_MATCHING_ALLOCATION" : "DISCREPANCY",
      titleValues: { exchange },
      sentence: [known ? { key: "DISCREPANCY_NO_MATCHING_ALLOCATION", values: { pair } } : { key: "discrepancy", values: {} }],
      link: { to: "/discrepancies", labelKey: "notifications.review" },
    };
  }

  return { ...base, icon: Info, titleKey: "unknown", titleValues: {}, sentence: [{ key: "unknown", values: {} }] };
}
