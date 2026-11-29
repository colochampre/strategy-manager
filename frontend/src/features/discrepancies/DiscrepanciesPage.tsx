import { useId } from "react";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { BookedList } from "@/features/discrepancies/BookedList";
import { DiscrepancyItem } from "@/features/discrepancies/DiscrepancyItem";
import type { DiscrepancyVariant } from "@/features/discrepancies/DiscrepancyItem";
import { DiscrepancyTable } from "@/features/discrepancies/DiscrepancyTable";
import { ReadLine, ReadState } from "@/features/discrepancies/ReadLine";
import { groupByExchange } from "@/features/discrepancies/groupByExchange";
import { FittedView } from "@/features/discrepancies/tableStyle";
import { useConfirmedDiscrepancies } from "@/shared/api/discrepancies";
import type { ConfirmedDiscrepancy, ConfirmedReading } from "@/shared/api/discrepancies";
import { useHashScroll } from "@/shared/lib/useHashScroll";
import { CountChip } from "@/shared/ui/CountChip";
import { PageHeader } from "@/shared/ui/PageHeader";

interface SectionProps {
  headingId: string;
  title: string;
  /** How many the section holds, written as its chip ("2 discrepancies"); no chip when there is nothing to count. */
  count?: string | undefined;
  note?: string;
  children: ReactNode;
}

/** The prototype's `.card` of ex18 (RD.10): the title with its count chip on the right and its note under it. */
function Section({ headingId, title, count, note, children }: SectionProps) {
  return (
    <section aria-labelledby={headingId} className="min-w-0 rounded-[10px] border border-rule bg-panel pb-1">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-[22px] pt-[18px]">
        <h2 id={headingId} className="font-display text-[17px] font-semibold text-ink">
          {title}
        </h2>
        {count !== undefined && <CountChip>{count}</CountChip>}
      </div>
      {note !== undefined && <p className="px-[22px] pt-1.5 text-xs text-ink-3">{note}</p>}
      {children}
    </section>
  );
}

interface ItemsProps {
  items: readonly ConfirmedDiscrepancy[];
  variant: DiscrepancyVariant;
  readAt: string;
  /** The id of the section's heading, the table's accessible name. */
  labelledBy: string;
}

/**
 * One list of discrepancy items, whatever exchange tab was last selected: a table with a row group per exchange
 * where it fits, one card per item under an exchange heading each where it does not.
 */
function Items({ items, variant, readAt, labelledBy }: ItemsProps) {
  return (
    <FittedView
      table={<DiscrepancyTable items={items} variant={variant} readAt={readAt} labelledBy={labelledBy} />}
      cards={groupByExchange(items).map((group) => (
        <ExchangeGroup key={group.exchange} exchange={group.exchange}>
          <div className="flex flex-col gap-4">
            {group.items.map((item) => (
              <DiscrepancyItem key={item.discrepancy_id} item={item} variant={variant} readAt={readAt} />
            ))}
          </div>
        </ExchangeGroup>
      ))}
    />
  );
}

interface ExchangeGroupProps {
  exchange: string;
  children: ReactNode;
}

function ExchangeGroup({ exchange, children }: ExchangeGroupProps) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="flex min-w-0 flex-col gap-2">
      <h3 id={headingId} className="font-mono text-sm font-medium text-ink-2">
        {exchange}
      </h3>
      {children}
    </section>
  );
}

interface ListsProps {
  reading: ConfirmedReading;
}

/** The three sections, in order: "Needs you", "Being booked" (only when not empty), "Booked automatically". */
function Lists({ reading }: ListsProps) {
  const { t } = useTranslation();
  const needsId = useId();
  const beingId = useId();
  const bookedId = useId();
  const { needs_owner: needsOwner, being_booked: beingBooked, booked } = reading;

  return (
    <>
      <Section
        headingId={needsId}
        title={t("discrepancies.section.needsYou")}
        count={needsOwner.length > 0 ? t("discrepancies.count.discrepancies", { count: needsOwner.length }) : undefined}
      >
        {needsOwner.length > 0 ? (
          <Items items={needsOwner} variant="needsYou" readAt={reading.read_at} labelledBy={needsId} />
        ) : (
          // The second sentence of the all-clear is false while a booking is under way.
          <p className="px-[22px] pb-3 pt-3 text-sm text-ink-2">
            {beingBooked.length > 0 ? t("discrepancies.empty.needsYouWhileBooking") : t("discrepancies.empty.needsYou")}
          </p>
        )}
      </Section>
      {beingBooked.length > 0 && (
        <Section
          headingId={beingId}
          title={t("discrepancies.section.beingBooked")}
          count={t("discrepancies.count.discrepancies", { count: beingBooked.length })}
          note={t("discrepancies.note.beingBooked")}
        >
          <Items items={beingBooked} variant="beingBooked" readAt={reading.read_at} labelledBy={beingId} />
        </Section>
      )}
      <Section
        headingId={bookedId}
        title={t("discrepancies.section.booked")}
        count={booked.length > 0 ? t("discrepancies.count.bookings", { count: booked.length }) : undefined}
        note={t("discrepancies.note.booked")}
      >
        {booked.length > 0 ? (
          <BookedList items={booked} labelledBy={bookedId} />
        ) : (
          <p className="px-[22px] pb-3 pt-3 text-sm text-ink-3">{t("discrepancies.empty.booked")}</p>
        )}
      </Section>
    </>
  );
}

/**
 * The confirmed discrepancies of the whole system (owner decision 66): the title, its sentence, the read line,
 * "Needs you", "Being booked" and "Booked automatically". It reads one query, the badge's own, and no exchange
 * scope. It never reads as an all-clear without having looked: a first read that has not answered or has failed
 * draws no list (K row 8), and `dry_run` draws its sentence and no list at all, whatever the route holds (note
 * N3, K row 14).
 */
export function DiscrepanciesPage() {
  const { t } = useTranslation();
  const confirmed = useConfirmedDiscrepancies();
  const reading = confirmed.data;
  // The items exist only once a read has answered, and not at all in dry run.
  useHashScroll(reading !== undefined && !reading.dry_run);

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        crumbs={[{ label: t("nav.admin") }, { label: t("discrepancies.title") }]}
        title={t("discrepancies.title")}
        subtitle={reading !== undefined ? t("discrepancies.lede") : undefined}
      />
      {reading === undefined ? (
        <ReadState status={confirmed.status} errorUpdateCount={confirmed.errorUpdateCount} />
      ) : (
        <>
          <ReadLine readAt={reading.read_at} stale={confirmed.status === "error"} />
          {reading.dry_run ? (
            <p role="status" className="rounded-md border border-rule-strong bg-panel p-4 text-sm text-ink-2">
              {t("discrepancies.read.dryRun")}
            </p>
          ) : (
            <Lists reading={reading} />
          )}
        </>
      )}
    </div>
  );
}
