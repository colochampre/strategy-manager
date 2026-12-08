import { useTranslation } from "react-i18next";

import { PaymentHistoryCard } from "@/features/plan/PaymentHistoryCard";
import { PendingPaymentCard } from "@/features/plan/PendingPaymentCard";
import { PlanSummaryCard } from "@/features/plan/PlanSummaryCard";
import { PlansCard } from "@/features/plan/PlansCard";
import { useMyBilling } from "@/shared/api/my-billing";
import { useMyPlan } from "@/shared/api/my-plan";
import { PageHeader } from "@/shared/ui/PageHeader";

/**
 * Plan (paid-plans PP.5e, D13, ex25): the plan in force with its limits, the balance and the renewal from it, the
 * purchase waiting for a payment, the plans and the history of payments. The server says everything; the panel only
 * lays it out. An administrator has no limit, so for them there is nothing to buy: only the plan and the history.
 */
export function PlanPage() {
  const { t } = useTranslation();
  const billing = useMyBilling();
  const plan = useMyPlan();

  const header = (
    <PageHeader
      crumbs={[{ label: t("settings.title"), to: "/settings" }, { label: t("nav.plan") }]}
      title={t("nav.plan")}
      subtitle={t("pageHeader.plan")}
    />
  );

  if (billing.isError || plan.isError) {
    return (
      <div className="flex flex-col gap-4">
        {header}
        <p role="alert" className="text-sm text-loss">
          {t("plan.failed")}
        </p>
      </div>
    );
  }
  if (billing.data === undefined || plan.data === undefined) {
    return (
      <div className="flex flex-col gap-4">
        {header}
        <p role="status" className="text-sm text-ink-2">
          {t("plan.loading")}
        </p>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {header}
      <PlanSummaryCard billing={billing.data} plan={plan.data} />
      {!plan.data.unlimited && billing.data.armed !== null && (
        <PendingPaymentCard armed={billing.data.armed} billing={billing.data} plan={plan.data} />
      )}
      {!plan.data.unlimited && <PlansCard billing={billing.data} plan={plan.data} />}
      <PaymentHistoryCard billing={billing.data} />
    </div>
  );
}
