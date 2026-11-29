import { Info, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { sentencesOf } from "@/features/discrepancies/DiscrepancyItem";
import type { DiscrepancyVariant } from "@/features/discrepancies/DiscrepancyItem";
import { StrategyLink } from "@/features/discrepancies/StrategyLink";
import { baseCurrencyOf, netDifference, quantityText, signedQuantityText } from "@/features/discrepancies/figures";
import { groupByExchange } from "@/features/discrepancies/groupByExchange";
import { CELL, FIGURE, GroupRow, HAS_TIP, HEAD, TableBox } from "@/features/discrepancies/tableStyle";
import type { ConfirmedDiscrepancy } from "@/shared/api/discrepancies";
import { cn } from "@/shared/lib/cn";
import { clockText, compactDateText, timeOfAnswerText } from "@/shared/lib/figure-text";
import { Tooltip } from "@/shared/ui/Tooltip";

interface DiscrepancyTableProps {
  items: readonly ConfirmedDiscrepancy[];
  variant: DiscrepancyVariant;
  /** The `read_at` of the answer the items belong to: a time on another UTC day is written with its date. */
  readAt: string;
  /** The id of the heading that names the table. */
  labelledBy: string;
}

const COLUMNS = 8;

type Translate = ReturnType<typeof useTranslation>["t"];

interface RowProps {
  item: ConfirmedDiscrepancy;
  variant: DiscrepancyVariant;
  readAt: string;
}

/** The mark of the row, in a slot of its own: the loss triangle of a Needs-you row, the grey dot of one being booked. */
function Mark({ item, variant }: Pick<RowProps, "item" | "variant">) {
  const { t } = useTranslation();
  const { headline } = sentencesOf(item, variant, t);
  return (
    <span className="inline-flex w-3.5 shrink-0 items-center justify-center">
      <Tooltip text={headline} describes={false}>
        {variant === "beingBooked" ? (
          <span role="img" aria-label={headline} className="inline-block size-2 cursor-help rounded-full bg-ink-3" />
        ) : (
          <span role="img" aria-label={headline} className="inline-flex cursor-help text-loss">
            <TriangleAlert aria-hidden="true" className="size-3.5" />
          </span>
        )}
      </Tooltip>
    </span>
  );
}

/** An (i) that says what the owner can do: close it by hand when no allocation matches, else ask for a reconciliation. */
function WhatYouCanDo({ item }: { item: ConfirmedDiscrepancy }) {
  const { t } = useTranslation();
  // One whole sentence per action: after the colon it goes on in lower case (ex18).
  const tip = t(item.kind === "NO_MATCHING_ALLOCATION" ? "discrepancies.tip.byHand" : "discrepancies.tip.manual");
  return (
    <Tooltip text={tip} describes={false} className="ml-1 inline-flex align-middle">
      <span role="img" aria-label={tip} className="inline-flex cursor-help text-ink-3">
        <Info aria-hidden="true" className="size-3.5" />
      </span>
    </Tooltip>
  );
}

function strategyCell(item: ConfirmedDiscrepancy, t: Translate): ReactNode {
  const { allocations } = item;
  if (allocations.length === 0) return <span className="text-ink-3">{t("discrepancies.label.noStrategy")}</span>;
  const [only] = allocations;
  if (allocations.length === 1 && only !== undefined) return <StrategyLink id={only.strategy_id} name={only.strategy_name} />;
  const names = allocations.map((allocation) => allocation.strategy_name ?? t("discrepancies.label.unknownStrategy")).join(", ");
  return (
    <Tooltip text={names} className={HAS_TIP}>
      {t("discrepancies.strategyCount", { count: allocations.length })}
    </Tooltip>
  );
}

interface NetProps {
  value: string;
  unit: string | null;
}

/** A figure with its base unit in muted text. */
function Net({ value, unit }: NetProps) {
  return (
    <>
      {value}
      {unit !== null && value !== "" && (
        <>
          {" "}
          <span className="text-ink-3">{unit}</span>
        </>
      )}
    </>
  );
}

function DiscrepancyRow({ item, variant, readAt }: RowProps) {
  const { t, i18n } = useTranslation();
  const locale = i18n.resolvedLanguage ?? "en";
  const unit = baseCurrencyOf(item.symbol, item.settlement_currency);
  const difference = netDifference(item.venue_net_base, item.ledger_net_base);
  const confirmedTime =
    item.confirmed_at === null
      ? null
      : `${compactDateText(item.confirmed_at, locale)} ${clockText(item.confirmed_at) ?? ""}`.trim();
  const lastCompared = timeOfAnswerText(item.last_observed_at, readAt, locale, true) ?? item.last_observed_at;

  return (
    <tr id={`discrepancy-${item.discrepancy_id}`}>
      <td className={cn(CELL, "font-mono tabular-nums text-ink-2")}>
        {confirmedTime !== null && (
          <Tooltip
            text={t("discrepancies.tip.lastCompared", { time: t("discrepancies.read.time", { time: lastCompared }) })}
            className={HAS_TIP}
          >
            {confirmedTime}
          </Tooltip>
        )}
      </td>
      <td className={cn(CELL, "text-ink")}>
        <Tooltip text={`${item.venue} · ${item.settlement_currency}`} className={HAS_TIP}>
          {item.symbol}
        </Tooltip>
      </td>
      <td className={cn(CELL, "text-ink")}>
        <span className="inline-flex items-center gap-2">
          <Mark item={item} variant={variant} />
          <Tooltip text={t(`discrepancies.kind.${item.kind}`)} className={HAS_TIP}>
            {t(`discrepancies.short.${item.kind}`)}
          </Tooltip>
        </span>
        {variant === "needsYou" && <WhatYouCanDo item={item} />}
      </td>
      <td className={cn(CELL, FIGURE, "text-ink-2")}>
        <Net value={quantityText(item.venue_net_base, locale)} unit={unit} />
      </td>
      <td className={cn(CELL, FIGURE, "text-ink-2")}>
        <Net value={quantityText(item.ledger_net_base, locale)} unit={unit} />
      </td>
      <td className={cn(CELL, FIGURE, "text-ink-2")}>
        <Net value={difference === null ? "" : signedQuantityText(difference, locale)} unit={unit} />
      </td>
      <td className={cn(CELL, "text-ink")}>{strategyCell(item, t)}</td>
      <td className={cn(CELL, "text-ink-2")}>{item.user_email}</td>
    </tr>
  );
}

/**
 * The prototype's ex18 (RD.10): "Needs you" and "Being booked" as a boxed table, one row group per exchange, one
 * row per discrepancy. The row keeps the id a link to it names (`#discrepancy-<id>`).
 */
export function DiscrepancyTable({ items, variant, readAt, labelledBy }: DiscrepancyTableProps) {
  const { t } = useTranslation();
  const heads: Array<[string, boolean]> = [
    [t("discrepancies.table.confirmed"), false],
    [t("discrepancies.table.pair"), false],
    [t("discrepancies.table.what"), false],
    [t("discrepancies.label.exchange"), true],
    [t("discrepancies.label.ledger"), true],
    [t("discrepancies.label.difference"), true],
    [t("discrepancies.table.strategy"), false],
    [t("discrepancies.label.user"), false],
  ];

  return (
    <TableBox>
      <table aria-labelledby={labelledBy} className="w-full border-collapse font-sans">
        <thead>
          <tr>
            {heads.map(([label, end], index) => (
              <th
                key={label}
                scope="col"
                className={cn(
                  HEAD,
                  end ? "text-right" : "text-left",
                  index === 0 && "rounded-tl-[7px]",
                  index === COLUMNS - 1 && "rounded-tr-[7px]",
                )}
              >
                {label}
              </th>
            ))}
          </tr>
        </thead>
        {groupByExchange(items).map((group, index) => (
          <tbody key={group.exchange} className="text-left [&>tr:last-child>td]:border-b-0">
            <GroupRow exchange={group.exchange} columns={COLUMNS} separated={index > 0} />
            {group.items.map((item) => (
              <DiscrepancyRow key={item.discrepancy_id} item={item} variant={variant} readAt={readAt} />
            ))}
          </tbody>
        ))}
      </table>
    </TableBox>
  );
}
