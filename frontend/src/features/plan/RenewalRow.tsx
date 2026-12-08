import { Info } from "lucide-react";
import { useTranslation } from "react-i18next";

import { PLAN_NAME_KEY, usdt } from "@/features/plan/plan-format";
import { refusalKey } from "@/features/plan/refusal";
import type { MyBilling, PaidPlan, Period } from "@/shared/api/my-billing";
import { useSaveRenewal } from "@/shared/api/my-billing";
import type { MyPlan } from "@/shared/api/my-plan";
import { cn } from "@/shared/lib/cn";
import { dayText } from "@/shared/lib/day-text";
import { parseDecimal } from "@/shared/lib/amount-text";
import { Segmented } from "@/shared/ui/Segmented";
import { Tooltip } from "@/shared/ui/Tooltip";

interface RenewalRowProps {
  billing: MyBilling;
  plan: MyPlan;
}

/**
 * The renewal from the balance (ex25's `.ren`, D14). Off by default; on, the plan's date draws exactly the period
 * chosen of the plan the next renewal buys, and the note under says whether the balance covers it. Another period is
 * never drawn instead. Every change is one `PUT /api/me/billing/renewal` with the three settings, and the page reads
 * them back; a refusal is worded under the row.
 */
export function RenewalRow({ billing, plan }: RenewalRowProps) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const save = useSaveRenewal();
  const on = billing.auto_renew;
  const period = billing.renewal_period;
  const buys: PaidPlan = billing.renewal_plan === "PRO" || billing.renewal_plan === "PREMIUM" ? billing.renewal_plan : plan.plan === "PREMIUM" ? "PREMIUM" : "PRO";
  const price = billing.prices[buys][period];
  const date = plan.plan_until === null ? "" : dayText(plan.plan_until, locale);
  const planName = t(PLAN_NAME_KEY[buys]);
  const periodName = t(`plan.period.${period}`);
  const covered = (parseDecimal(billing.balance) ?? 0) >= (parseDecimal(price) ?? 0);
  const refusal = refusalKey(save.data, save.isError);

  const change = (next: { auto_renew?: boolean; period?: Period }) =>
    save.mutate({
      auto_renew: next.auto_renew ?? on,
      period: next.period ?? period,
      renewal_plan: billing.renewal_plan,
    });

  const label = t("plan.renewal.title");
  return (
    <div className="border-t border-rule">
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 px-[22px] pt-4 pb-[18px]">
        <div className="min-w-0">
          <b className="mb-[3px] flex items-center gap-1.5 text-sm font-medium text-ink">
            {label}
            <Tooltip text={on ? t("plan.renewal.tipOn", { date, plan: planName, period: periodName }) : t("plan.renewal.tipOff", { date })}>
              <Info aria-label={t("plan.moreInfo")} role="img" className="size-[15px] text-ink-3" />
            </Tooltip>
          </b>
          <span className="text-[13px] leading-normal text-ink-2">
            {on
              ? t("plan.renewal.descriptionOn", { date, price: usdt(price, locale), period: periodName, plan: planName })
              : t("plan.renewal.descriptionOff")}
            {billing.renewal_plan !== null && billing.renewal_plan !== plan.plan && (
              <> {t("plan.renewal.thenBuys", { plan: t(PLAN_NAME_KEY[billing.renewal_plan]) })}</>
            )}
          </span>
        </div>
        <div className="flex flex-none items-center gap-3.5">
          <div className={cn(!on && "opacity-50")}>
            <Segmented
              label={t("plan.renewal.periodLabel")}
              size="sm"
              disabled={!on || save.isPending}
              value={period}
              options={[
                { value: "MONTH", label: t("plan.monthly") },
                { value: "YEAR", label: t("plan.yearly") },
              ]}
              onChange={(next) => change({ period: next })}
            />
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={on}
            aria-label={label}
            disabled={save.isPending}
            onClick={() => change({ auto_renew: !on })}
            className={cn(
              "relative h-6 w-11 flex-none rounded-xl border border-rule after:absolute after:top-[3px] after:size-4 after:rounded-full after:bg-ink after:content-[''] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gain disabled:opacity-60",
              on ? "bg-gain after:left-6" : "bg-panel-2 after:left-1",
            )}
          />
        </div>
      </div>
      {on && (
        <p className={cn("m-0 -mt-1.5 px-[22px] pb-[18px] text-[12.5px]", covered ? "text-ink-3" : "text-grace-ink")}>
          {t(covered ? "plan.renewal.covers" : "plan.renewal.short", {
            balance: usdt(billing.balance, locale),
            period: periodName,
            plan: planName,
            price: usdt(price, locale),
            date,
          })}
        </p>
      )}
      {refusal !== null && (
        <p role="alert" className="m-0 -mt-1.5 px-[22px] pb-[18px] text-sm text-loss">
          {t(`plan.refused.${refusal}`)}
        </p>
      )}
    </div>
  );
}
