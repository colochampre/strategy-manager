import { Check } from "lucide-react";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";

import { Panel, PlanPill } from "@/features/plan/Panel";
import { MoveDownDialog, MoveUpDialog, PayAgainDialog } from "@/features/plan/PlanDialogs";
import { BUTTON_SM, BUTTON_SM_LINE } from "@/features/plan/PlanDialog";
import { PLAN_NAME_KEY, PLAN_RANK, usdt } from "@/features/plan/plan-format";
import { refusalKey } from "@/features/plan/refusal";
import type { Plan } from "@/shared/api/admin-users";
import type { BillingEntry, MyBilling, PaidPlan, Period } from "@/shared/api/my-billing";
import { usePurchase, useSaveRenewal } from "@/shared/api/my-billing";
import type { MyPlan } from "@/shared/api/my-plan";
import { cn } from "@/shared/lib/cn";
import { dayText } from "@/shared/lib/day-text";
import { Segmented } from "@/shared/ui/Segmented";

/**
 * How long a purchase counts as "just bought": a second "Pay" inside it asks before arming another purchase (PP.5a).
 * The ledger's own clock decides, the newest purchase row against now.
 */
export const JUST_BOUGHT_MS = 10 * 60 * 1000;

const PAID: readonly PaidPlan[] = ["PRO", "PREMIUM"];

function justBought(entries: readonly BillingEntry[], now: number): BillingEntry | undefined {
  const last = entries.find((entry) => entry.kind === "PURCHASE");
  return last !== undefined && now - Date.parse(last.created_at) <= JUST_BOUGHT_MS ? last : undefined;
}

type Action = "pay" | "moveUp" | "moveDown" | "keep" | "none";

/**
 * What a paid plan's card offers (D20): while no plan runs (Free, or the grace) any plan is paid for; while one runs,
 * paying is for that plan, a higher one is reached by moving up, which applies at once, and a lower one by choosing it
 * as the plan the next renewal buys, which applies at the end of the period.
 */
function actionOf(target: PaidPlan, plan: MyPlan, billing: MyBilling, now: number): Action {
  const running = plan.plan !== "FREE" && plan.plan_until !== null && Date.parse(plan.plan_until) > now;
  if (!running || target === plan.plan) return "pay";
  if (PLAN_RANK[target] > PLAN_RANK[plan.plan]) return billing.move_up?.plan === target ? "moveUp" : "none";
  return billing.renewal_plan === target ? "keep" : "moveDown";
}

function Feature({ children }: { children: ReactNode }) {
  return (
    <li className="flex items-center gap-2">
      <Check aria-hidden="true" className="size-3.5 flex-none text-gain" />
      {children}
    </li>
  );
}

/** The plans, by month or by year, with their limits and what each offers the user (ex25's "Planes"). */
export function PlansCard({ billing, plan }: { billing: MyBilling; plan: MyPlan }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const [period, setPeriod] = useState<Period>("MONTH");
  const [dialog, setDialog] = useState<{ kind: "up" | "down" | "again"; target: PaidPlan } | null>(null);
  const purchase = usePurchase();
  const keep = useSaveRenewal();
  const now = Date.now();
  const bought = justBought(billing.entries, now);
  const refusal = refusalKey(purchase.data, purchase.isError) ?? refusalKey(keep.data, keep.isError);

  const pay = async (target: PaidPlan) => {
    const result = await purchase.mutateAsync({ plan: target, period });
    if (result.kind === "done") setDialog(null);
  };

  const card = (each: Plan) => {
    const current = each === plan.plan;
    const limit = billing.limits[each];
    const action = each === "FREE" ? "none" : actionOf(each, plan, billing, now);
    const name = t(PLAN_NAME_KEY[each]);
    const price = each === "FREE" ? "0" : usdt(billing.prices[each][period], locale).replace(/[.,]00$/, "");
    const other: Period = period === "MONTH" ? "YEAR" : "MONTH";
    return (
      <div
        key={each}
        className={cn("flex flex-col gap-3 rounded-[10px] border bg-ground p-[18px]", current ? "border-gain/55" : "border-rule")}
      >
        <div className="flex min-h-6 items-center justify-between">
          <b className="font-display text-base font-semibold text-ink">{name}</b>
          {current && <PlanPill plan={each}>{t("plan.cards.current")}</PlanPill>}
        </div>
        <div className="flex items-baseline gap-1.5">
          <span className="font-mono text-[28px] leading-none font-medium tabular-nums text-ink">{price}</span>
          <span className="text-[13px] text-ink-3">{each === "FREE" ? "USDT" : t("plan.cards.perPeriod", { period: t(`plan.pricePer.${period}`) })}</span>
        </div>
        <div className="-mt-1.5 min-h-[18px] text-[12.5px] text-ink-3">
          {each !== "FREE" && t(`plan.cards.or.${other}`, { price: usdt(billing.prices[each][other], locale).replace(/[.,]00$/, "") })}
        </div>
        <ul className="m-0 grid list-none gap-1.5 p-0 text-[13px] text-ink-2">
          <Feature>{t("plan.cards.strategies", { count: limit.strategies })}</Feature>
          <Feature>{t("plan.cards.subscriptions", { count: limit.subscriptions })}</Feature>
        </ul>
        <div className="mt-auto flex min-h-[30px] items-center gap-2 pt-1">
          {each === "FREE" && plan.plan !== "FREE" && (
            <span className="text-xs text-ink-3">{t("plan.cards.fallsToFree")}</span>
          )}
          {action === "pay" && each !== "FREE" && (
            <button
              type="button"
              className={current ? BUTTON_SM_LINE : BUTTON_SM}
              disabled={purchase.isPending}
              onClick={() => (bought === undefined ? void pay(each) : setDialog({ kind: "again", target: each }))}
            >
              {t(`plan.cards.pay.${period}`)}
            </button>
          )}
          {action === "moveUp" && each !== "FREE" && (
            <button type="button" className={BUTTON_SM} onClick={() => setDialog({ kind: "up", target: each })}>
              {t("plan.cards.moveUp", { plan: name })}
            </button>
          )}
          {action === "moveDown" && each !== "FREE" && (
            <button type="button" className={BUTTON_SM} onClick={() => setDialog({ kind: "down", target: each })}>
              {t("plan.cards.moveDown", { plan: name })}
            </button>
          )}
          {action === "keep" && (
            <>
              <span className="text-xs text-ink-3">
                {t("plan.cards.startsOn", { date: plan.plan_until === null ? "" : dayText(new Date(Date.parse(plan.plan_until) + 1000).toISOString(), locale) })}
              </span>
              <button
                type="button"
                className={BUTTON_SM}
                disabled={keep.isPending}
                onClick={() => keep.mutate({ auto_renew: billing.auto_renew, period: billing.renewal_period, renewal_plan: null })}
              >
                {t("plan.cards.keep", { plan: t(PLAN_NAME_KEY[plan.plan]) })}
              </button>
            </>
          )}
        </div>
      </div>
    );
  };

  return (
    <Panel
      title={t("plan.cards.title")}
      action={
        <Segmented
          label={t("plan.cards.periodLabel")}
          size="sm"
          value={period}
          options={[
            { value: "MONTH", label: t("plan.monthly") },
            { value: "YEAR", label: t("plan.yearly") },
          ]}
          onChange={setPeriod}
        />
      }
    >
      <div className="grid gap-3 px-[22px] pt-4 pb-2 md:grid-cols-3">
        {card("FREE")}
        {PAID.map(card)}
      </div>
      {refusal !== null && (
        <p role="alert" className="m-0 px-[22px] pt-2 text-sm text-loss">
          {t(`plan.refused.${refusal}`)}
        </p>
      )}
      <p className="m-0 flex items-center gap-2 px-[22px] pt-1.5 pb-5 text-[13px] text-ink-3">{t("plan.cards.note")}</p>
      {dialog?.kind === "up" && <MoveUpDialog billing={billing} plan={plan} target={dialog.target} onClose={() => setDialog(null)} />}
      {dialog?.kind === "down" && <MoveDownDialog billing={billing} plan={plan} target={dialog.target} onClose={() => setDialog(null)} />}
      {dialog?.kind === "again" && bought?.plan != null && bought.period !== null && (bought.plan === "PRO" || bought.plan === "PREMIUM") && (
        <PayAgainDialog
          bought={{ plan: bought.plan, period: bought.period }}
          plan={dialog.target}
          period={period}
          busy={purchase.isPending}
          refusal={refusalKey(purchase.data, purchase.isError)}
          onConfirm={() => void pay(dialog.target)}
          onClose={() => setDialog(null)}
        />
      )}
    </Panel>
  );
}
