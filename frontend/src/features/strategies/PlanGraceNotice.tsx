import { Info, TriangleAlert } from "lucide-react";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { PlanChoiceDialog } from "@/features/strategies/PlanChoiceDialog";
import { type MyPlan, useMyPlan } from "@/shared/api/my-plan";
import { cn } from "@/shared/lib/cn";
import { dayText } from "@/shared/lib/day-text";
import { PLAN_PATH } from "@/shared/layout/navItems";
import { GAIN_OUTLINE } from "@/shared/ui/button-styles";

const DAY_MS = 86_400_000;

/** The amber button (ex24's `.btn.dec`): an outline in the amber's own ink, as the notice it sits in. */
const BUTTON_DECIDE =
  "inline-flex h-9 items-center rounded-lg border border-grace/55 bg-transparent px-3.5 text-sm font-medium whitespace-nowrap text-grace-ink hover:bg-grace/10 focus-visible:outline-2 focus-visible:outline-grace";
/** Renew, ex25's `.btn.line`: a green outline (L26), 36 px beside the amber button and 30 px beside the grey one. */
const RENEW = cn(
  GAIN_OUTLINE,
  "inline-flex h-9 items-center rounded-lg px-3.5 text-sm whitespace-nowrap focus-visible:outline-2 focus-visible:outline-gain",
);
const RENEW_SM = cn(
  GAIN_OUTLINE,
  "inline-flex h-[30px] items-center rounded-lg px-[11px] text-[13px] whitespace-nowrap focus-visible:outline-2 focus-visible:outline-gain",
);
/** The grey notice's button (`.btn.sm`). */
const BUTTON_CHANGE =
  "inline-flex h-[30px] items-center rounded-lg border border-rule-strong bg-panel-2 px-[11px] text-[13px] font-medium text-ink hover:border-ink-3 focus-visible:outline-2 focus-visible:outline-gain";

/** A UTC calendar day as `YYYY-MM-DD`: the day boundary the whole panel uses. */
const utcDay = (instant: number) => new Date(instant).toISOString().slice(0, 10);

/** A list as the reader's language joins it ("A and B", "A y B"). */
function listText(items: readonly string[], locale: string): string {
  return new Intl.ListFormat(locale, { style: "long", type: "conjunction" }).format(items);
}

/** What the notice needs of the plan, or `null` when there is nothing to say: no grace, or a user with no limit. */
function graceOf(plan: MyPlan) {
  if (plan.unlimited || plan.grace_until === null || plan.plan_until === null || plan.falls_back_to === null) return null;
  const graceEnds = Date.parse(plan.grace_until);
  if (Number.isNaN(graceEnds)) return null;
  return { until: plan.grace_until, lapsed: plan.plan_until, graceEnds, fallback: plan.falls_back_to };
}

/**
 * The notice over My strategies and My subscriptions while the user's plan is in its grace (PP.4, ex24). It is amber,
 * the colour of "needs your decision", until the user chooses what stays active; then it is grey and says what they
 * chose, with a way to change it. It draws nothing for a user without a grace or without a limit: the server says
 * which, the panel computes no plan rule. A plan it cannot read draws nothing either, since the lists below it are the
 * page.
 */
export function PlanGraceNotice() {
  const { t, i18n } = useTranslation();
  const titleId = useId();
  const [choosing, setChoosing] = useState(false);
  const { data: plan } = useMyPlan();
  const grace = plan === undefined ? null : graceOf(plan);
  if (plan === undefined || grace === null) return null;

  const locale = i18n.language;
  const { fallback } = grace;
  const planName = t(`users.plan.${plan.plan.toLowerCase()}`);
  const fallbackName = t(`users.plan.${fallback.plan.toLowerCase()}`);
  const until = dayText(grace.until, locale);
  const stopsOn = dayText(new Date(grace.graceEnds + DAY_MS).toISOString(), locale);
  const now = Date.now();
  // From the start of the day before the grace's last day, in UTC days as every date here: a plan date is the last
  // second of its day, so a day before the end itself would fall at that day's very end.
  const lastDay = !plan.choice_made && now >= Date.parse(`${utcDay(grace.graceEnds)}T00:00:00Z`) - DAY_MS;
  const title = lastDay
    ? t(utcDay(now) === utcDay(grace.graceEnds) ? "strategies.grace.titleToday" : "strategies.grace.titleTomorrow", {
        plan: planName,
        until,
      })
    : t("strategies.grace.title", { plan: planName, lapsed: dayText(grace.lapsed, locale), until });

  // What was kept, the strategies then the subscriptions, a group with none saying so; nothing at all is said once.
  const keptGroups = [
    plan.strategies.filter((row) => row.kept).map((row) => row.name),
    plan.subscriptions.filter((row) => row.kept).map((row) => row.strategy_name),
  ];
  const nothing = t("strategies.grace.chosenNothing");
  const kept = keptGroups.every((group) => group.length === 0)
    ? nothing
    : keptGroups.map((group) => (group.length === 0 ? nothing : listText(group, locale))).join("; ");
  const body = plan.choice_made
    ? t("strategies.grace.chosen", { fallback: fallbackName, kept, stopsOn })
    : t(lastDay ? "strategies.grace.bodyLast" : "strategies.grace.body", {
        fallback: fallbackName,
        limits: listText(
          [
            t("strategies.grace.plan.ownStrategies", { count: fallback.strategies }),
            t("strategies.grace.plan.subscriptions", { count: fallback.subscriptions }),
          ],
          locale,
        ),
        activeStrategies: plan.active.strategies,
        activeSubscriptions: plan.active.subscriptions,
      });
  const Icon = plan.choice_made ? Info : TriangleAlert;

  return (
    <>
      <section
        aria-labelledby={titleId}
        className={cn(
          "flex items-center justify-between gap-5 rounded-[10px] border px-[18px] py-3.5",
          plan.choice_made ? "border-rule bg-panel" : "border-grace/55 bg-grace-soft",
        )}
      >
        <div className="flex min-w-0 items-start gap-3">
          <Icon aria-hidden="true" className={cn("mt-px size-[18px] flex-none", plan.choice_made ? "text-ink-3" : "text-grace")} />
          <div>
            <b id={titleId} className="mb-[3px] block text-sm font-medium text-ink">
              {title}
            </b>
            <span className="text-[13px] leading-normal text-ink-2">{body}</span>
          </div>
        </div>
        <span className="flex flex-none items-center gap-2">
          {/* Renewing is the way out that needs no choice (D10): it leads to where the plan is managed. */}
          <Link to={PLAN_PATH} className={plan.choice_made ? RENEW_SM : RENEW}>
            {t("strategies.grace.renew")}
          </Link>
          <button type="button" onClick={() => setChoosing(true)} className={plan.choice_made ? BUTTON_CHANGE : BUTTON_DECIDE}>
            {t(plan.choice_made ? "strategies.grace.change" : "strategies.grace.choose")}
          </button>
        </span>
      </section>
      {choosing && (
        <PlanChoiceDialog plan={plan} fallback={fallback} stopsOn={stopsOn} onClose={() => setChoosing(false)} />
      )}
    </>
  );
}
