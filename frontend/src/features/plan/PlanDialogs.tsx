import { useTranslation } from "react-i18next";

import { BUTTON_SM, BUTTON_SM_LINE, DialogText, MoveBox, PlanDialog } from "@/features/plan/PlanDialog";
import { dayAfter, daysBetween, PLAN_NAME_KEY, usdt } from "@/features/plan/plan-format";
import { refusalKey } from "@/features/plan/refusal";
import type { MyBilling, PaidPlan, Period } from "@/shared/api/my-billing";
import { useMoveUp, useSaveRenewal } from "@/shared/api/my-billing";
import type { MyPlan } from "@/shared/api/my-plan";
import { dayText } from "@/shared/lib/day-text";

interface DialogProps {
  billing: MyBilling;
  plan: MyPlan;
  onClose: () => void;
}

function Refusal({ code }: { code: string | null }) {
  const { t } = useTranslation();
  if (code === null) return null;
  return (
    <p role="alert" className="m-0 text-sm text-loss">
      {t(`plan.refused.${code}`)}
    </p>
  );
}

/**
 * Moving up (ex25, D15): applies at once and moves the date, charging nothing. It says what the days left become and the
 * new date, which the server worked out (`billing.move_up`), and that every renewal from there is a full period. A
 * purchase armed for a plan below the target is cancelled by the move up itself, in the server's transaction; one
 * armed for the target stays.
 */
export function MoveUpDialog({ billing, plan, target, onClose }: DialogProps & { target: PaidPlan }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const move = useMoveUp();
  const preview = billing.move_up;
  const busy = move.isPending;
  const refusal = refusalKey(move.data, move.isError);
  if (preview === null || plan.plan_until === null) return null;

  const targetName = t(PLAN_NAME_KEY[target]);
  const currentName = t(PLAN_NAME_KEY[plan.plan]);
  const limit = billing.limits[target];
  const now = Date.now();
  const days = daysBetween(now, plan.plan_until);
  const newDays = daysBetween(now, preview.until);
  const newUntil = dayText(preview.until, locale);
  // A move up always reaches the highest paid plan above the one in force, so an armed purchase is below the target
  // exactly when it names another plan.
  const cancelled = billing.armed !== null && billing.armed.plan !== target ? billing.armed : null;

  const confirm = async () => {
    const result = await move.mutateAsync(target);
    if (result.kind === "done") onClose();
  };

  return (
    <PlanDialog title={t("plan.moveUp.title", { plan: targetName })} onClose={onClose} busy={busy} onSubmit={() => void confirm()}>
      <DialogText>
        {t("plan.moveUp.description", {
          plan: targetName,
          strategies: t("strategies.grace.plan.ownStrategies", { count: limit.strategies }),
          subscriptions: t("strategies.grace.plan.subscriptions", { count: limit.subscriptions }),
          days: t("plan.days", { count: days }),
          current: currentName,
          newDays: t("plan.days", { count: newDays }),
        })}
      </DialogText>
      <MoveBox
        fromLabel={t("plan.moveUp.today")}
        from={t("plan.moveUp.until", { plan: currentName, date: dayText(plan.plan_until, locale) })}
        toLabel={t("plan.moveUp.onConfirm")}
        to={t("plan.moveUp.until", { plan: targetName, date: newUntil })}
      />
      <DialogText>
        {t("plan.moveUp.afterwards", {
          date: newUntil,
          plan: targetName,
          month: usdt(billing.prices[target].MONTH, locale),
          year: usdt(billing.prices[target].YEAR, locale),
        })}
      </DialogText>
      <Refusal code={refusal} />
      <div className="flex items-center justify-between gap-3">
        <span className="text-[12.5px] text-ink-3">
          {cancelled === null
            ? ""
            : t("plan.moveUp.cancelsPending", {
                period: t(`plan.period.${cancelled.period}`),
                plan: t(PLAN_NAME_KEY[cancelled.plan]),
              })}
        </span>
        <span className="flex gap-2">
          <button type="button" className={BUTTON_SM} onClick={onClose} disabled={busy}>
            {t("plan.dialog.cancel")}
          </button>
          <button type="submit" className={BUTTON_SM_LINE} disabled={busy}>
            {t("plan.moveUp.confirm", { plan: targetName })}
          </button>
        </span>
      </div>
    </PlanDialog>
  );
}

/**
 * Moving down (ex25, D15): applies at the end of the period, so it only chooses the plan the next renewal buys, which is
 * saving `renewal_plan` and keeping the renewal's other two settings as they are.
 */
export function MoveDownDialog({ billing, plan, target, onClose }: DialogProps & { target: PaidPlan }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const save = useSaveRenewal();
  const refusal = refusalKey(save.data, save.isError);
  if (plan.plan_until === null) return null;

  const targetName = t(PLAN_NAME_KEY[target]);
  const currentName = t(PLAN_NAME_KEY[plan.plan]);
  const limit = billing.limits[target];
  const period: Period = billing.renewal_period;
  const exceeds = plan.active.strategies > limit.strategies || plan.active.subscriptions > limit.subscriptions;

  const confirm = async () => {
    const result = await save.mutateAsync({ auto_renew: billing.auto_renew, period, renewal_plan: target });
    if (result.kind === "done") onClose();
  };

  return (
    <PlanDialog title={t("plan.moveDown.title", { plan: targetName })} onClose={onClose} busy={save.isPending} onSubmit={() => void confirm()}>
      <DialogText>
        {t("plan.moveDown.description", { current: currentName, plan: targetName, until: dayText(plan.plan_until, locale) })}
      </DialogText>
      <MoveBox
        fromLabel={t("plan.moveDown.untilLabel", { date: dayText(plan.plan_until, locale) })}
        from={currentName}
        toLabel={t("plan.moveDown.fromLabel", { date: dayText(dayAfter(plan.plan_until), locale) })}
        to={t("plan.moveDown.price", { plan: targetName, price: usdt(billing.prices[target][period], locale), period: t(`plan.pricePer.${period}`) })}
      />
      <DialogText>
        {t("plan.moveDown.limits", {
          plan: targetName,
          strategies: t("strategies.grace.plan.ownStrategies", { count: limit.strategies }),
          subscriptions: t("strategies.grace.plan.subscriptions", { count: limit.subscriptions }),
          activeStrategies: plan.active.strategies,
          activeSubscriptions: plan.active.subscriptions,
        })}
        {exceeds && <> {t("plan.moveDown.exceeds", { plan: targetName })}</>}
      </DialogText>
      <Refusal code={refusal} />
      <div className="flex items-center justify-between gap-3">
        <span className="text-[12.5px] text-ink-3">{t("plan.moveDown.back", { current: currentName })}</span>
        <span className="flex gap-2">
          <button type="button" className={BUTTON_SM} onClick={onClose} disabled={save.isPending}>
            {t("plan.dialog.cancel")}
          </button>
          <button type="submit" className={BUTTON_SM_LINE} disabled={save.isPending}>
            {t("plan.moveDown.confirm", { plan: targetName })}
          </button>
        </span>
      </div>
    </PlanDialog>
  );
}

/**
 * Paying again right after a purchase (PP.5a): a second "Pay" arms another purchase, which the next payment buys, so the
 * panel asks before arming it while a plan was just bought.
 */
export function PayAgainDialog({
  bought,
  plan,
  period,
  busy,
  refusal,
  onConfirm,
  onClose,
}: {
  bought: { plan: PaidPlan; period: Period };
  plan: PaidPlan;
  period: Period;
  busy: boolean;
  refusal: string | null;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  return (
    <PlanDialog title={t("plan.payAgain.title")} onClose={onClose} busy={busy} onSubmit={onConfirm}>
      <DialogText>
        {t("plan.payAgain.description", {
          lastPeriod: t(`plan.period.${bought.period}`),
          lastPlan: t(PLAN_NAME_KEY[bought.plan]),
          period: t(`plan.period.${period}`),
          plan: t(PLAN_NAME_KEY[plan]),
        })}
      </DialogText>
      <Refusal code={refusal} />
      <div className="flex justify-end gap-2">
        <button type="button" className={BUTTON_SM} onClick={onClose} disabled={busy}>
          {t("plan.dialog.cancel")}
        </button>
        <button type="submit" className={BUTTON_SM_LINE} disabled={busy}>
          {t("plan.payAgain.confirm")}
        </button>
      </div>
    </PlanDialog>
  );
}
