import { useTranslation } from "react-i18next";

import { Panel } from "@/features/plan/Panel";
import { explorerUrl, hashOf, isNetwork, PLAN_NAME_KEY, shortHash, usdt } from "@/features/plan/plan-format";
import type { BillingEntry, MyBilling } from "@/shared/api/my-billing";
import { cn } from "@/shared/lib/cn";
import { dayText } from "@/shared/lib/day-text";
import { CountChip } from "@/shared/ui/CountChip";
import { TABLE_BOX, TABLE_CELL, TABLE_HEAD } from "@/shared/ui/table-styles";

const NUMBER = "text-right font-mono tabular-nums";

function Movement({ entry }: { entry: BillingEntry }) {
  const { t, i18n } = useTranslation();
  const until = entry.plan_until_after === null ? null : dayText(entry.plan_until_after, i18n.language);
  const plan = entry.plan === null ? "" : t(PLAN_NAME_KEY[entry.plan]);
  const text =
    entry.kind === "PAYMENT"
      ? t("plan.history.payment")
      : entry.kind === "MOVE_UP"
        ? t("plan.history.moveUp", { plan })
        : t("plan.history.purchase", { plan, period: entry.period === null ? "" : t(`plan.period.${entry.period}`) });
  return (
    <>
      {text}
      {until !== null && <span className="mt-0.5 block text-xs text-ink-3">{t("plan.history.until", { date: until })}</span>}
    </>
  );
}

function Transaction({ entry }: { entry: BillingEntry }) {
  const { t } = useTranslation();
  if (entry.tx_id === null || !isNetwork(entry.network)) return <span className="text-ink-3">—</span>;
  const hash = hashOf(entry.tx_id);
  return (
    <a
      href={explorerUrl(entry.network, hash)}
      target="_blank"
      rel="noreferrer"
      title={t("plan.history.explorer", { network: t(`plan.network.${entry.network}`) })}
      className="border-b border-dotted border-ink-3 font-mono text-xs text-ink-2 hover:text-ink"
    >
      {shortHash(hash)}
    </a>
  );
}

/** What moved the balance: each payment received, each plan bought with it and each move up, with the balance after. */
export function PaymentHistoryCard({ billing }: { billing: MyBilling }) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  // A renewal that was not done moved nothing: its notice says it, and the table lists what moved the balance.
  const entries = billing.entries.filter((entry) => entry.kind !== "RENEWAL_NOT_DONE");
  const headingId = "plan-history-title";
  return (
    <Panel
      title={t("plan.history.title")}
      headingId={headingId}
      action={<CountChip testId="plan-history-count">{t("plan.history.count", { count: entries.length })}</CountChip>}
    >
      <div className="px-[22px] pt-3 pb-[22px]">
        {entries.length === 0 ? (
          <p className="m-0 py-3 text-[13px] text-ink-3">{t("plan.history.empty")}</p>
        ) : (
          <div className={TABLE_BOX}>
            <table aria-labelledby={headingId} className="w-full border-collapse">
              <thead>
                <tr>
                  <th scope="col" className={TABLE_HEAD}>{t("plan.history.date")}</th>
                  <th scope="col" className={TABLE_HEAD}>{t("plan.history.movement")}</th>
                  <th scope="col" className={TABLE_HEAD}>{t("plan.history.network")}</th>
                  <th scope="col" className={TABLE_HEAD}>{t("plan.history.transaction")}</th>
                  <th scope="col" className={cn(TABLE_HEAD, "text-right")}>{t("plan.history.amount")}</th>
                  <th scope="col" className={cn(TABLE_HEAD, "text-right")}>{t("plan.history.balance")}</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((entry) => (
                  <tr key={`${entry.created_at}-${entry.kind}-${entry.balance_after}-${entry.tx_id ?? ""}`}>
                    <td className={TABLE_CELL}>{dayText(entry.created_at, locale)}</td>
                    <td className={TABLE_CELL}>
                      <Movement entry={entry} />
                    </td>
                    <td className={cn(TABLE_CELL, isNetwork(entry.network) ? "" : "text-ink-3")}>
                      {isNetwork(entry.network) ? t(`plan.network.${entry.network}`) : "—"}
                    </td>
                    <td className={TABLE_CELL}>
                      <Transaction entry={entry} />
                    </td>
                    <td className={cn(TABLE_CELL, NUMBER, entry.kind === "PAYMENT" && "text-gain")}>{usdt(entry.amount, locale, true)}</td>
                    <td className={cn(TABLE_CELL, NUMBER)}>{usdt(entry.balance_after, locale)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Panel>
  );
}
