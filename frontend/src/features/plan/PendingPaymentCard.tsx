import { BookOpen, Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import { Link } from "react-router";

import { PAYMENTS_ANCHOR } from "@/features/guide/items";
import { BUTTON_SM, BUTTON_SM_DANGER } from "@/features/plan/PlanDialog";
import { Panel } from "@/features/plan/Panel";
import { addPeriod, centsUp, endOfDay, dayOf, PLAN_NAME_KEY, usdt, usdtToCopy } from "@/features/plan/plan-format";
import { refusalKey } from "@/features/plan/refusal";
import type { ArmedPurchase, MyBilling, Network } from "@/shared/api/my-billing";
import { useCancelPurchase, useDepositAddress } from "@/shared/api/my-billing";
import type { MyPlan } from "@/shared/api/my-plan";
import { copyText } from "@/shared/lib/clipboard";
import { dayText } from "@/shared/lib/day-text";
import { IconButton } from "@/shared/ui/IconButton";
import { InlineStatus } from "@/shared/ui/InlineStatus";
import { Segmented } from "@/shared/ui/Segmented";

const NETWORKS: readonly Network[] = ["TRON", "BSC"];

/**
 * The date the armed purchase extends from (D20): the plan's date while the same plan runs and during the grace, so
 * paying late gains nothing; the date the move up gives for a higher plan while a lower one runs; the end of today
 * when no plan is in force. `null` says the last: it starts today.
 */
function extendsFrom(armed: ArmedPurchase, plan: MyPlan, billing: MyBilling, now: number): string | null {
  if (plan.plan === "FREE" || plan.plan_until === null) return null;
  const running = Date.parse(plan.plan_until) > now;
  if (!running && plan.grace_until === null) return null;
  if (running && billing.move_up !== null && billing.move_up.plan === armed.plan && armed.plan !== plan.plan) {
    return billing.move_up.until;
  }
  return plan.plan_until;
}

/** The pending payment (ex25's "Pago pendiente"): the network, the user's own address, what is missing, and cancelling. */
export function PendingPaymentCard({ armed, billing, plan }: { armed: ArmedPurchase; billing: MyBilling; plan: MyPlan }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const [network, setNetwork] = useState<Network>(() => billing.deposit_addresses[0]?.network ?? "TRON");
  const [copied, setCopied] = useState<"address" | "amount" | "failed" | null>(null);
  const assign = useDepositAddress();
  const cancel = useCancelPurchase();
  const asked = useRef(new Set<Network>());
  const given = billing.deposit_addresses.find((each) => each.network === network)?.address;

  // The address is assigned when the user asks to pay, which arming a purchase is: once per network, never on a read.
  const { mutate: ask } = assign;
  useEffect(() => {
    if (given !== undefined || asked.current.has(network)) return;
    asked.current.add(network);
    ask(network);
  }, [given, network, ask]);

  const planName = t(PLAN_NAME_KEY[armed.plan]);
  const periodName = t(`plan.period.${armed.period}`);
  const networkName = t(`plan.network.${network}`);
  const from = extendsFrom(armed, plan, billing, Date.now());
  const until = addPeriod(from ?? endOfDay(dayOf(Date.now())), armed.period);
  const span = t(`plan.span.${armed.period}`);
  const addressRefusal = refusalKey(assign.data, assign.isError);
  const cancelRefusal = refusalKey(cancel.data, cancel.isError);
  // Rounded up to the cent, so sending exactly what is shown covers the purchase.
  const toSend = centsUp(armed.missing);
  const amount = usdt(toSend, locale);

  const copy = async (what: "address" | "amount", text: string) => {
    setCopied((await copyText(text)) ? what : "failed");
  };

  return (
    <Panel
      title={t("plan.pending.title", { period: periodName, plan: planName })}
      action={
        <span className="rounded-md border border-rule bg-ground px-2.5 py-[3px] text-[12.5px] text-ink-2">
          {t("plan.pending.waiting")}
        </span>
      }
    >
      <div className="grid gap-8 px-[22px] pt-4 pb-[22px] lg:grid-cols-[1fr_360px]">
        <div className="flex min-w-0 flex-col gap-4">
          <div>
            <div className="mb-1.5 text-[12.5px] text-ink-3">{t("plan.pending.network")}</div>
            <Segmented
              label={t("plan.pending.network")}
              value={network}
              options={NETWORKS.map((each) => ({ value: each, label: t(`plan.networkFull.${each}`) }))}
              onChange={(next) => {
                setCopied(null);
                setNetwork(next);
              }}
            />
          </div>
          <div>
            <div className="mb-1.5 text-[12.5px] text-ink-3">{t("plan.pending.address", { network: networkName })}</div>
            <div className="flex items-center gap-2">
              <div
                data-testid="deposit-address"
                className="flex h-[38px] min-w-0 flex-1 items-center overflow-hidden rounded-lg border border-rule bg-ground px-3 font-mono text-[13.5px] whitespace-nowrap text-ink"
              >
                {given ?? (addressRefusal === null ? "…" : "")}
              </div>
              <IconButton
                label={t("plan.pending.copyAddress")}
                icon={Copy}
                disabled={given === undefined}
                onClick={() => void copy("address", given ?? "")}
              />
            </div>
            {addressRefusal !== null && (
              <p role="alert" className="mt-2 text-sm text-loss">
                {t(`plan.refused.${addressRefusal}`)}
              </p>
            )}
          </div>
          <div>
            <div className="mb-1.5 text-[12.5px] text-ink-3">{t("plan.pending.amount")}</div>
            <div className="flex items-center gap-2">
              <div data-testid="pending-amount" className="flex h-[54px] min-w-0 flex-1 items-center overflow-hidden rounded-lg border border-rule bg-ground px-3 font-mono text-2xl whitespace-nowrap text-ink">
                {amount}
                <small className="ml-2.5 font-sans text-sm text-ink-3">USDT</small>
              </div>
              <IconButton label={t("plan.pending.copyAmount")} icon={Copy} onClick={() => void copy("amount", usdtToCopy(toSend))} />
            </div>
            <div className="mt-1.5 text-xs text-ink-3">
              {t("plan.pending.breakdown", {
                period: periodName,
                plan: planName,
                price: usdt(armed.price, locale),
                balance: usdt(billing.balance, locale),
                missing: amount,
              })}
            </div>
            <InlineStatus
              tone={copied === "failed" ? "failure" : "neutral"}
              message={copied === "failed" ? t("plan.pending.copyFailed") : copied === null ? null : t("plan.pending.copied")}
            />
          </div>
          <div className="flex items-center gap-2.5 rounded-lg border border-dashed border-rule-strong px-3.5 py-[11px] text-[13px] text-ink-2">
            <i aria-hidden="true" className="size-2 flex-none rounded-full bg-gain shadow-[0_0_0_3px] shadow-gain/25" />
            {t("plan.pending.wait")}
          </div>
        </div>
        <div className="flex min-w-0 flex-col gap-4">
          <ol className="m-0 grid list-none gap-3 p-0 text-[13px] leading-normal text-ink-2">
            {([1, 2, 3, 4] as const).map((step) => (
              <li key={step} className="flex gap-2.5">
                <i className="size-5 flex-none rounded-full border border-rule-strong text-center font-mono text-[11px] leading-[18px] text-ink-2 not-italic">
                  {step}
                </i>
                <span>
                  <Trans
                    i18nKey={`plan.pending.step${step}`}
                    values={{ network: t(`plan.networkFull.${network}`), amount }}
                    components={{ b: <b className="font-medium text-ink" /> }}
                  />
                </span>
              </li>
            ))}
          </ol>
          <div className="border-t border-rule-soft pt-3.5 text-[13px] leading-normal text-ink-2">
            {from === null
              ? t("plan.pending.extendsToday", { plan: planName, span, until: dayText(until, locale) })
              : t("plan.pending.extends", { plan: planName, span, from: dayText(from, locale), until: dayText(until, locale) })}
          </div>
          <div className="flex justify-end gap-2">
            <Link to={{ pathname: "/guide", hash: PAYMENTS_ANCHOR }} className={BUTTON_SM}>
              <BookOpen aria-hidden="true" className="size-4" />
              {t("plan.pending.guide")}
            </Link>
            <button type="button" className={BUTTON_SM_DANGER} disabled={cancel.isPending} onClick={() => cancel.mutate(undefined)}>
              {t("plan.pending.cancel")}
            </button>
          </div>
          {cancelRefusal !== null && (
            <p role="alert" className="m-0 text-sm text-loss">
              {t(`plan.refused.${cancelRefusal}`)}
            </p>
          )}
        </div>
      </div>
    </Panel>
  );
}
