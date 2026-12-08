import { Info } from "lucide-react";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { Panel, PlanPill } from "@/features/plan/Panel";
import { daysBetween, PLAN_NAME_KEY, usdt } from "@/features/plan/plan-format";
import { RenewalRow } from "@/features/plan/RenewalRow";
import type { MyBilling } from "@/shared/api/my-billing";
import type { MyPlan } from "@/shared/api/my-plan";
import { dayText } from "@/shared/lib/day-text";
import { Tooltip } from "@/shared/ui/Tooltip";

function Stat({ label, tip, value, note }: { label: string; tip?: string; value: ReactNode; note: string }) {
  const { t } = useTranslation();
  return (
    <div className="border-r border-rule px-6 pt-4 pb-[18px] last:border-r-0 max-lg:nth-[2n]:border-r-0">
      <small className="mb-1 flex items-center gap-1 text-[12.5px] text-ink-3">
        {label}
        {tip !== undefined && (
          <Tooltip text={tip}>
            <Info aria-label={t("plan.moreInfo")} role="img" className="size-[13px]" />
          </Tooltip>
        )}
      </small>
      <span className="font-mono text-xl font-medium tabular-nums text-ink">{value}</span>
      <span className="mt-[3px] block text-[12.5px] text-ink-3">{note}</span>
    </div>
  );
}

/**
 * The plan in force (ex25's "Su plan"): which, until when, how much of what it allows is active, and the balance, which
 * is not refunded; and under them the renewal from the balance. The server says all of it: the panel computes no plan
 * rule, it only lays the figures out.
 */
export function PlanSummaryCard({ billing, plan }: { billing: MyBilling; plan: MyPlan }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const name = t(PLAN_NAME_KEY[plan.plan]);
  const limit = billing.limits[plan.plan];
  const now = Date.now();
  const running = plan.plan_until !== null && Date.parse(plan.plan_until) > now;

  const price =
    plan.plan === "FREE"
      ? t("plan.summary.free")
      : t("plan.summary.perMonth", { price: usdt(billing.prices[plan.plan].MONTH, locale) });

  let until: string;
  let untilNote: string;
  if (plan.plan === "FREE" || plan.plan_until === null) {
    until = "—";
    untilNote = t("plan.summary.noEnd");
  } else {
    until = dayText(plan.plan_until, locale);
    if (running) {
      const days = daysBetween(now, plan.plan_until);
      untilNote = days <= 0 ? t("plan.summary.today") : t("plan.summary.inDays", { count: days });
    } else {
      untilNote = plan.grace_until === null ? "" : t("plan.summary.grace", { date: dayText(plan.grace_until, locale) });
    }
  }

  const active = plan.unlimited
    ? `${plan.active.strategies} · ${plan.active.subscriptions}`
    : t("plan.summary.activeOf", {
        strategies: plan.active.strategies,
        strategiesLimit: limit.strategies,
        subscriptions: plan.active.subscriptions,
        subscriptionsLimit: limit.subscriptions,
      });

  return (
    <Panel title={t("plan.summary.title")} action={<PlanPill plan={plan.plan}>{name}</PlanPill>}>
      <div className="mt-4 grid grid-cols-2 border-t border-rule lg:grid-cols-4">
        <Stat label={t("plan.summary.plan")} value={name} note={plan.unlimited ? t("plan.summary.noLimit") : price} />
        <Stat label={t("plan.summary.until")} value={until} note={untilNote} />
        <Stat
          label={t("plan.summary.active")}
          value={active}
          note={plan.unlimited ? t("plan.summary.noLimit") : t("plan.summary.activeNote")}
        />
        <Stat
          label={t("plan.summary.balance")}
          tip={t("plan.summary.balanceTip")}
          value={
            <>
              {usdt(billing.balance, locale)}
              <span className="ml-1 font-sans text-xs text-ink-3">USDT</span>
            </>
          }
          note={t("plan.summary.noRefund")}
        />
      </div>
      {!plan.unlimited && plan.plan !== "FREE" && <RenewalRow billing={billing} plan={plan} />}
    </Panel>
  );
}
