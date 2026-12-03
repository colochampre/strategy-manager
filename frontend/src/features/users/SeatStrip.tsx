import { useTranslation } from "react-i18next";

import type { SeatSurvey } from "@/shared/api/admin-users";
import { cn } from "@/shared/lib/cn";
import { Tooltip } from "@/shared/ui/Tooltip";

type SeatKind = "admin" | "premium" | "pro" | "free" | "empty" | "margin";

/** One plan in one teal family, the higher the more intense; Free and Admin grey; no alert colour (ex22). */
const KIND_STYLE: Record<SeatKind, string> = {
  admin: "border-ink-2 bg-ink-2",
  premium: "border-gain bg-gain",
  pro: "border-gain/60 bg-gain/42",
  free: "border-ink-3/60 bg-ink-3/45",
  empty: "border-rule-strong",
  margin: "border-dashed border-ink-3",
};

/** The seats in the order the strip draws them: Admin, Premium, Pro, Free, then the free ones, the margin last. */
function seatKinds(survey: SeatSurvey): SeatKind[] {
  const { held_by_plan: byPlan, limit, margin, held } = survey;
  const kinds: SeatKind[] = [
    ...Array<SeatKind>(byPlan.ADMIN).fill("admin"),
    ...Array<SeatKind>(byPlan.PREMIUM).fill("premium"),
    ...Array<SeatKind>(byPlan.PRO).fill("pro"),
    ...Array<SeatKind>(byPlan.FREE).fill("free"),
  ];
  while (kinds.length < limit) {
    // The last `margin` seats are the ones the system keeps free, unless a held seat has already reached them.
    kinds.push(kinds.length >= limit - margin && kinds.length >= held ? "margin" : "empty");
  }
  return kinds.slice(0, limit);
}

const HAS_TIP = "cursor-help underline decoration-dotted underline-offset-2";

/**
 * The Cloudflare Access seat survey above the users' table (paid-plans PP.0, ex22): the seats held out of the limit,
 * one cell per seat, a legend with each count, and on the right how many users hold none. Not drawn while no survey
 * has run.
 */
export function SeatStrip({ survey }: { survey: SeatSurvey }) {
  const { t } = useTranslation();
  if (survey.observed_at === null) return null;
  const label = t("users.seats.held", { held: survey.held, limit: survey.limit });
  const free = survey.limit - survey.held;
  const legend: Array<[SeatKind, string, number, string?]> = [
    ["admin", t("users.seats.admin"), survey.held_by_plan.ADMIN],
    ["premium", t("users.seats.premium"), survey.held_by_plan.PREMIUM],
    ["pro", t("users.seats.pro"), survey.held_by_plan.PRO],
    ["free", t("users.seats.free"), survey.held_by_plan.FREE],
    ["empty", t("users.seats.empty"), free],
    ["margin", t("users.seats.margin"), survey.margin, t("users.seats.marginTip", { margin: survey.margin })],
  ];
  return (
    <div data-testid="seat-strip" className="grid gap-3 border-b border-rule-soft px-[22px] pt-4 pb-[18px]">
      <div className="flex flex-wrap items-baseline gap-2.5">
        <span className="font-mono text-[11px] font-medium tracking-[0.09em] text-ink-3 uppercase">{t("users.seats.title")}</span>
        <b data-testid="seat-held" className="font-mono text-[22px] leading-none font-semibold text-ink">
          {survey.held}
          <small className="text-sm font-medium text-ink-3"> / {survey.limit}</small>
        </b>
        <span className="ml-auto text-[12.5px] text-ink-3">
          <Tooltip text={t("users.seats.withoutTip")} placement="below" className={cn("inline-flex", HAS_TIP)}>
            {t("users.seats.without", { count: survey.users_without_seat })}
          </Tooltip>
        </span>
      </div>
      <div role="img" aria-label={label} className="grid grid-cols-[repeat(50,minmax(0,1fr))] gap-[3px]">
        {seatKinds(survey).map((kind, index) => (
          <i key={index} data-testid="seat-cell" data-kind={kind} className={cn("h-4 rounded-xs border", KIND_STYLE[kind])} />
        ))}
      </div>
      <ul aria-label={t("users.seats.legend")} className="flex flex-wrap gap-x-[18px] gap-y-1.5 text-[12.5px] text-ink-2">
        {legend.map(([kind, name, count, tip]) => {
          const item = (
            <>
              <i aria-hidden="true" className={cn("size-[11px] rounded-xs border", KIND_STYLE[kind])} />
              {name} <b className="font-mono text-[12.5px] font-medium text-ink">{count}</b>
            </>
          );
          return (
            <li key={kind}>
              {tip === undefined ? (
                <span className="inline-flex items-center gap-[7px]">{item}</span>
              ) : (
                <Tooltip text={tip} className={cn("inline-flex items-center gap-[7px]", HAS_TIP)}>
                  {item}
                </Tooltip>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
