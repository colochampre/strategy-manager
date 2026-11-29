import type { ReactNode } from "react";

import { cn } from "@/shared/lib/cn";
import { useIsWide } from "@/shared/layout/useIsWide";
import { useTableFits } from "@/shared/layout/useTableFits";

/**
 * The prototype's `.tbl-w.t` of ex18 (RD.10): the strategy lists' table, headings of 12 px and cells of 12.5 px
 * padded 10 / 8 px, so that the eight columns of the discrepancies fit the card (at the Users table's 13 px the
 * first one needed 1041 of 1052 px).
 */
export const HEAD = "whitespace-nowrap border-b border-rule bg-ground px-2 py-2.5 text-[12px] font-medium text-ink-3 first:pl-3.5 last:pr-3";
export const CELL = "whitespace-nowrap border-b border-rule-soft px-2 py-2.5 text-[12.5px] first:pl-3.5 last:pr-3";
/** A figure: the mono face with tabular numerals, ending at the end of its cell. */
export const FIGURE = "text-right font-mono tabular-nums";
/** The dotted line under a word that has a tip (`.tip`). */
export const HAS_TIP = "inline-flex cursor-help underline decoration-dotted underline-offset-2";

/** Tailwind's `md`: below it the page's table gives way to cards, whatever its box holds. */
const MD_QUERY = "(min-width: 768px)";

interface TableBoxProps {
  children: ReactNode;
}

/** The boxed table: the table's own parent, as `useTableFits` measures it. It never scrolls: the cards take over. */
export function TableBox({ children }: TableBoxProps) {
  return <div className="mx-4 mb-3 mt-3 rounded-lg border border-rule">{children}</div>;
}

interface GroupRowProps {
  exchange: string;
  columns: number;
  /** Not the first row group: a rule above it. */
  separated: boolean;
}

/** The row-group header of an exchange (`tr.grp`). */
export function GroupRow({ exchange, columns, separated }: GroupRowProps) {
  return (
    <tr>
      <th
        colSpan={columns}
        scope="rowgroup"
        className={cn(
          "bg-panel pb-1.5 pl-3.5 pt-3 text-left font-mono text-[11px] font-medium uppercase tracking-[0.09em] text-ink-3",
          separated && "border-t border-rule",
        )}
      >
        {exchange.toUpperCase()}
      </th>
    </tr>
  );
}

interface FittedViewProps {
  table: ReactNode;
  cards: ReactNode;
}

/**
 * The table where its box holds it, the cards where it does not (L45): ONE of the two is rendered, never both
 * hidden by CSS, so the links, ids and accessible names exist once.
 */
export function FittedView({ table, cards }: FittedViewProps) {
  const wide = useIsWide(MD_QUERY);
  const { ref, fits } = useTableFits();
  const asTable = wide && fits;
  return (
    <div ref={ref} className={asTable ? undefined : "flex flex-col gap-4 p-4"}>
      {asTable ? table : cards}
    </div>
  );
}
