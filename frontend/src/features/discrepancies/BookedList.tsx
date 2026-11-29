import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { StrategyLink } from "@/features/discrepancies/StrategyLink";
import { baseCurrencyOf, quantityText } from "@/features/discrepancies/figures";
import { groupByExchange } from "@/features/discrepancies/groupByExchange";
import { CELL, FIGURE, FittedView, GroupRow, HEAD, TableBox } from "@/features/discrepancies/tableStyle";
import type { BookedItem } from "@/shared/api/discrepancies";
import { cn } from "@/shared/lib/cn";
import { clockText, compactDateText } from "@/shared/lib/figure-text";

interface BookedListProps {
  items: readonly BookedItem[];
  /** The id of the heading that names the list, for the table's accessible name. */
  labelledBy: string;
}

const COLUMNS = 8;
const LABEL = "text-[10px] uppercase tracking-[0.09em] text-ink-3";

type Translate = ReturnType<typeof useTranslation>["t"];

/** What every row says of a booking, written once for the table and the card. */
interface Written {
  date: string;
  time: string | null;
  quantity: string;
  unit: string | null;
  by: string;
  now: string;
}

function writtenOf(item: BookedItem, locale: string, t: Translate): Written {
  const unit = baseCurrencyOf(item.symbol, item.settlement_currency);
  const quantity = quantityText(item.quantity, locale);
  return {
    date: compactDateText(item.decided_at, locale),
    time: clockText(item.decided_at),
    quantity: unit === null ? quantity : `${quantity} ${unit}`,
    unit,
    by: t(item.decided_by === "owner" ? "discrepancies.by.owner" : "discrepancies.by.automatic"),
    now: t(item.discrepancy_open ? "discrepancies.now.waiting" : "discrepancies.now.agrees"),
  };
}

interface RowProps {
  item: BookedItem;
  locale: string;
}

function BookingRow({ item, locale }: RowProps) {
  const { t } = useTranslation();
  const written = writtenOf(item, locale, t);
  const quantity = quantityText(item.quantity, locale);
  return (
    <tr>
      <td className={cn(CELL, "font-mono tabular-nums text-ink-2")}>
        {written.time === null ? written.date : `${written.date} ${written.time}`}
      </td>
      <td className={cn(CELL, "text-ink")}>{item.symbol}</td>
      <td className={cn(CELL, "text-ink-2")}>{item.side}</td>
      <td className={cn(CELL, FIGURE, "text-ink-2")}>
        {quantity}
        {written.unit !== null && (
          <>
            {" "}
            <span className="text-ink-3">{written.unit}</span>
          </>
        )}
      </td>
      <td className={cn(CELL, "text-ink")}>
        <StrategyLink id={item.strategy_id} name={item.strategy_name} />
      </td>
      <td className={cn(CELL, FIGURE, "text-ink-2")}>{item.fill_count}</td>
      <td className={cn(CELL, "text-ink-2")}>{written.by}</td>
      <td className={cn(CELL, item.discrepancy_open ? "text-ink-3" : "text-ink-2")}>{written.now}</td>
    </tr>
  );
}

/** The table: one row group per exchange so that the columns line up. */
function BookedTable({ items, labelledBy }: BookedListProps) {
  const { t, i18n } = useTranslation();
  const locale = i18n.resolvedLanguage ?? "en";
  const heads: Array<[string, boolean]> = [
    [t("discrepancies.table.booked"), false],
    [t("discrepancies.table.pair"), false],
    [t("discrepancies.table.side"), false],
    [t("discrepancies.table.quantity"), true],
    [t("discrepancies.table.strategy"), false],
    [t("discrepancies.table.fills"), true],
    [t("discrepancies.table.by"), false],
    [t("discrepancies.table.now"), false],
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
              <BookingRow key={item.proposal_id} item={item} locale={locale} />
            ))}
          </tbody>
        ))}
      </table>
    </TableBox>
  );
}

interface CardValueProps {
  label: string;
  /** The value takes the whole row of the card. */
  full?: boolean;
  /** The value is prose (a name, a sentence), not a figure. */
  prose?: boolean;
  children: ReactNode;
}

function CardValue({ label, full = false, prose = false, children }: CardValueProps) {
  return (
    <div className={cn(full && "col-span-2")}>
      <dt className={LABEL}>{label}</dt>
      <dd className={cn("text-ink-2", prose && "font-sans")}>{children}</dd>
    </div>
  );
}

/** One card of the phone layout: the pair and side, how it was booked at the head, the values in two columns. */
function BookingCard({ item, locale }: RowProps) {
  const { t } = useTranslation();
  const written = writtenOf(item, locale, t);
  const booked = written.time === null ? written.date : `${written.date} ${written.time}`;

  return (
    <article
      aria-label={`${item.symbol} ${item.side}`}
      className="flex min-w-0 flex-col gap-2.5 rounded-lg border border-rule bg-panel p-3.5"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <span className="font-display text-base font-semibold text-ink">
          {item.symbol}
          <span className="ml-1.5 font-mono text-xs font-normal text-ink-2">{item.side}</span>
        </span>
        <span className="font-sans text-[11px] text-ink-2">{written.by}</span>
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-2 font-mono text-xs tabular-nums">
        <CardValue label={t("discrepancies.table.booked")}>{booked}</CardValue>
        <CardValue label={t("discrepancies.table.quantity")}>{written.quantity}</CardValue>
        <CardValue label={t("discrepancies.table.strategy")} full prose>
          <StrategyLink id={item.strategy_id} name={item.strategy_name} />
        </CardValue>
        <CardValue label={t("discrepancies.table.fills")}>{item.fill_count}</CardValue>
        <CardValue label={t("discrepancies.table.now")} prose>
          {written.now}
        </CardValue>
      </dl>
    </article>
  );
}

/**
 * The bookings of the last 30 days (owner decision 66, Q5): a table with one row group per exchange where it
 * fits and one card per booking where it does not. It renders ONE of the two, never both hidden by CSS, so the
 * links and the accessible names exist once. A booking is a result, never red.
 */
export function BookedList({ items, labelledBy }: BookedListProps) {
  const { i18n } = useTranslation();
  const locale = i18n.resolvedLanguage ?? "en";
  return (
    <FittedView
      table={<BookedTable items={items} labelledBy={labelledBy} />}
      cards={groupByExchange(items).map((group) => (
        <ExchangeCards key={group.exchange} exchange={group.exchange}>
          {group.items.map((item) => (
            <BookingCard key={item.proposal_id} item={item} locale={locale} />
          ))}
        </ExchangeCards>
      ))}
    />
  );
}

interface ExchangeCardsProps {
  exchange: string;
  children: ReactNode;
}

function ExchangeCards({ exchange, children }: ExchangeCardsProps) {
  return (
    <section aria-label={exchange} className="flex min-w-0 flex-col gap-2">
      <h3 className="font-mono text-sm font-medium text-ink-2">{exchange}</h3>
      <div className="flex flex-col gap-4">{children}</div>
    </section>
  );
}
