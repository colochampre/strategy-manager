import { type ReactNode, useId } from "react";

import type { Plan } from "@/shared/api/admin-users";
import { cn } from "@/shared/lib/cn";
import { PILL } from "@/shared/ui/Pill";

/**
 * The prototype's `.pill.sm.p-fr` / `p-po` / `p-pm`: the paid plans in one teal family, the higher one more intense,
 * 20 px tall (the same tones the Users table draws).
 */
const PILL_TONE: Record<Plan, string> = {
  FREE: "border-ink-3 bg-notif-notice-soft text-ink-2",
  PRO: "border-gain border-b-gain/40 bg-notif-operation-soft text-gain-bright",
  PREMIUM: "border-gain border-b-gain/40 bg-gain/35 text-ink",
};

export function PlanPill({ plan, children }: { plan: Plan; children: ReactNode }) {
  return <span className={cn(PILL, "h-5 px-2 text-[11.5px]", PILL_TONE[plan])}>{children}</span>;
}

interface PanelProps {
  title: string;
  /** What sits right of the title: a pill, a chip or a segmented control. */
  action?: ReactNode;
  /** The id of the title, so a table in the body can be named by it. */
  headingId?: string;
  children: ReactNode;
}

/**
 * The prototype's `.card` of ex25: a 10 px panel with a 1 px rule and a header of the title (17 px display) with its
 * action. The body has no padding of its own, since ex25's stat row and its renewal row run edge to edge.
 */
export function Panel({ title, action, headingId: given, children }: PanelProps) {
  const ownId = useId();
  const headingId = given ?? ownId;
  return (
    <section aria-labelledby={headingId} className="rounded-[10px] border border-rule bg-panel">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-3.5 px-[22px] pt-[18px]">
        <h2 id={headingId} className="font-display text-[17px] font-semibold text-ink">
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}
