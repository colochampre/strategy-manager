import { type KeyboardEvent, type SyntheticEvent, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { addMonths, dayOf, instantOf } from "@/features/users/plan";
import type { TipPlacement } from "@/features/strategies/StrategyTableCells";
import { type AdminUser, type AssignPlanResult, type Plan, useAssignPlan, useSeatSurvey } from "@/shared/api/admin-users";
import { cn } from "@/shared/lib/cn";
import { dayText } from "@/shared/lib/day-text";
import { GAIN_OUTLINE } from "@/shared/ui/button-styles";
import { InlineStatus } from "@/shared/ui/InlineStatus";
import { Segmented } from "@/shared/ui/Segmented";
import { Tooltip } from "@/shared/ui/Tooltip";

const PLAN_KEY: Record<Plan, string> = { FREE: "users.plan.free", PRO: "users.plan.pro", PREMIUM: "users.plan.premium" };
const PLANS: readonly Plan[] = ["FREE", "PRO", "PREMIUM"];

/** The prototype's `.pill.sm.p-fr` / `p-po` / `p-pm`: the paid plans in one teal family, the higher one more intense. */
const PILL_TONE: Record<Plan, string> = {
  FREE: "border-ink-3 bg-notif-notice-soft text-ink-2",
  PRO: "border-gain border-b-gain/40 bg-notif-operation-soft text-gain-bright",
  PREMIUM: "border-gain border-b-gain/40 bg-gain/35 text-ink",
};
/** A user with no seat: the pill is hollow and dashed, and adds no width. */
const PILL_NO_SEAT = "border-dashed border-ink-3 bg-transparent text-ink-3";

/** The prototype's `.btn.sm`: 30 px, 13 px text, on the raised panel colour. */
const BUTTON_SM =
  "inline-flex h-[30px] items-center rounded-lg border border-rule-strong bg-panel-2 px-[11px] text-[13px] font-medium text-ink hover:border-ink-3 focus-visible:outline-2 focus-visible:outline-gain disabled:opacity-50";
/** Save: ex23 draws it filled, but every green button in the app is an outline (L26), dimmed while it cannot save. */
const BUTTON_SM_SAVE = cn(
  GAIN_OUTLINE,
  "inline-flex h-[30px] items-center rounded-lg px-[11px] text-[13px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gain disabled:opacity-45",
);

/** The name the open pill gives itself and the panel anchors to; only one panel is open at a time. */
const ANCHOR = "[anchor-name:--plan-panel]";
/**
 * The panel hangs under its pill's left edge, as ex23 draws it, through CSS anchor positioning (classes, not an inline
 * style, which the CSP forbids), as the alert expiry's does; it flips above where there is no room below. A browser
 * without anchor positioning centres it with a backdrop, as the other dialogs are.
 */
const ANCHORED_PANEL = [
  "fixed inset-0 m-auto w-[calc(100%-2rem)] max-w-[300px] rounded-[10px] border border-rule-strong bg-panel-2 p-0 text-ink shadow-[0_12px_32px_rgb(0_0_0/0.45)] backdrop:bg-ground/80 motion-safe:animate-dialog-in",
  "supports-[position-anchor:--a]:[position-anchor:--plan-panel] supports-[position-anchor:--a]:inset-auto supports-[position-anchor:--a]:m-0",
  "supports-[position-anchor:--a]:top-[calc(anchor(bottom)+6px)] supports-[position-anchor:--a]:left-[anchor(left)]",
  "supports-[position-anchor:--a]:[position-try-fallbacks:flip-block] supports-[position-anchor:--a]:backdrop:bg-transparent",
].join(" ");

function nameOf(user: AdminUser): string {
  return user.identity === null ? user.email : `${user.identity.first_name} ${user.identity.last_name}`;
}

/** The text of a refusal: the kind decides, never the server's wording. */
function refusalKey(result: AssignPlanResult | undefined, failed: boolean): string | null {
  if (failed) return "users.planPanel.failed";
  switch (result?.kind) {
    case "needsEndDate":
      return "users.planPanel.needsEndDate";
    case "endDatePassed":
      return "users.planPanel.endDatePassed";
    case "freeHasNoEndDate":
      return "users.planPanel.freeHasNoEndDate";
    case "notFound":
      return "users.planPanel.notFound";
    case "unknown":
      return "users.planPanel.failed";
    default:
      return null;
  }
}

/**
 * The small panel the plan pill opens (ex23's `.xpop`): today's plan, Free / Pro / Premium, the end date a paid plan
 * needs, "+1 month" and "+1 year", and Cancel and Save. A native `<dialog>` upgraded to a modal where the browser
 * supports it, anchored to its pill, as the alert expiry's is. Escape and the browser's `cancel` close it without
 * sending anything.
 */
function PlanPanel({ user, onClose }: { user: AdminUser; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const change = useAssignPlan();
  // Free's limits as the server enforces them; the page already reads this for the strip, so it is cached.
  const freeLimits = useSeatSurvey().data?.free_limits;
  const today = dayOf(new Date());
  const current = user.plan_in_force;
  const running = current !== "FREE" && user.plan_until !== null;
  // The date a payment would count from: the one in force while the plan runs, today otherwise.
  const base = running && user.plan_until !== null ? dayOf(user.plan_until) : today;
  const [plan, setPlan] = useState<Plan>(current);
  const [until, setUntil] = useState(running && user.plan_until !== null ? dayOf(user.plan_until) : "");
  const paid = plan !== "FREE";
  const passed = paid && until !== "" && until <= today;

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (dialog === null) return undefined;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    return () => {
      if (typeof dialog.close === "function") dialog.close();
    };
  }, []);

  const cancel = () => {
    if (!change.isPending) onClose();
  };
  const handleKeyDown = (event: KeyboardEvent<HTMLDialogElement>) => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    cancel();
  };
  const handleCancelEvent = (event: SyntheticEvent<HTMLDialogElement>) => {
    event.preventDefault();
    cancel();
  };
  const save = () => {
    change.mutate(
      { id: user.id, plan, until: paid ? instantOf(until) : null },
      {
        onSuccess: (result) => {
          if (result.kind === "changed") onClose();
        },
      },
    );
  };

  const planName = (value: Plan) => t(PLAN_KEY[value]);
  const todayLine =
    running && user.plan_until !== null
      ? t("users.planPanel.todayUntil", { plan: planName(current), date: dayText(user.plan_until, i18n.language) })
      : t("users.planPanel.today", { plan: planName(current) });
  const fromLine =
    base === today ? t("users.planPanel.fromToday") : t("users.planPanel.fromDate", { date: dayText(base, i18n.language) });
  const refused = refusalKey(change.data, change.isError);

  return (
    <dialog
      ref={dialogRef}
      aria-label={t("users.planPanel.title", { name: nameOf(user) })}
      onKeyDown={handleKeyDown}
      onCancel={handleCancelEvent}
      className={ANCHORED_PANEL}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!change.isPending) save();
        }}
        className="flex flex-col gap-2.5 p-3.5 text-left text-[12.5px] whitespace-normal text-ink-2"
      >
        <div className="flex flex-col gap-0.5">
          <b className="text-[13px] font-medium text-ink">{t("users.planPanel.title", { name: nameOf(user) })}</b>
          <span className="text-xs">{todayLine}</span>
        </div>
        <div className="self-start">
          <Segmented
            label={t("users.planPanel.group")}
            size="sm"
            options={PLANS.map((value) => ({ value, label: planName(value) }))}
            value={plan}
            onChange={setPlan}
            disabled={change.isPending}
          />
        </div>
        {paid && (
          <>
            <div className="flex flex-col gap-1">
              <label htmlFor={titleId} className="text-xs">
                {t("users.planPanel.until")}
              </label>
              <input
                id={titleId}
                type="date"
                value={until}
                aria-invalid={passed}
                onChange={(event) => setUntil(event.target.value)}
                className={cn(
                  "h-[38px] w-full rounded-lg border bg-ground px-2.5 font-mono text-[13px] text-ink focus-visible:outline-2 focus-visible:outline-gain",
                  passed ? "border-loss" : "border-rule",
                )}
              />
            </div>
            <div className="flex gap-1.5">
              <button type="button" className={BUTTON_SM} onClick={() => setUntil(addMonths(base, 1))} disabled={change.isPending}>
                {t("users.planPanel.plusMonth")}
              </button>
              <button type="button" className={BUTTON_SM} onClick={() => setUntil(addMonths(base, 12))} disabled={change.isPending}>
                {t("users.planPanel.plusYear")}
              </button>
            </div>
          </>
        )}
        {passed ? (
          <span className="text-xs text-loss">{t("users.planPanel.past")}</span>
        ) : (
          <span className="text-xs">
            {paid
              ? fromLine
              : freeLimits === undefined
                ? t("users.planPanel.toFreeUnknown")
                : t("users.planPanel.toFree", freeLimits)}{" "}
            {t("users.planPanel.recorded")}
          </span>
        )}
        <InlineStatus tone="failure" message={refused === null ? null : t(refused)} />
        <div className="flex justify-between gap-2">
          <span />
          <span className="flex gap-2">
            <button type="button" className={BUTTON_SM} onClick={cancel} disabled={change.isPending}>
              {t("users.planPanel.cancel")}
            </button>
            <button type="submit" className={BUTTON_SM_SAVE} disabled={change.isPending || (paid && (until === "" || passed))}>
              {change.isPending ? t("users.planPanel.saving") : t("users.planPanel.save")}
            </button>
          </span>
        </div>
      </form>
    </dialog>
  );
}

/**
 * A user's Plan cell (ex22, ex23): the plan in force as a pill that is also the button opening its panel, so the
 * column adds no width. A user the seat survey saw without a seat has the hollow dashed pill; the tip says until when
 * a paid plan runs, since when and why the seat went, and that the user gets it back by signing in.
 */
export function PlanCell({ user, placement }: { user: AdminUser; placement: TipPlacement }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const current = user.plan_in_force;
  const sentences: string[] = [];
  if (current !== "FREE" && user.grace_until !== null) {
    // In its grace the plan has already ended: the sentence says until when the grace runs, not the plan's own date.
    sentences.push(t("users.plan.grace", { plan: t(PLAN_KEY[current]), date: dayText(user.grace_until, i18n.language) }));
  } else if (current !== "FREE" && user.plan_until !== null) {
    sentences.push(t("users.plan.until", { plan: t(PLAN_KEY[current]), date: dayText(user.plan_until, i18n.language) }));
  }
  const seat = user.seat;
  const seatless = seat !== null && !seat.held;
  if (seatless) {
    const since =
      seat.lost_at !== null && seat.lost_reason !== null
        ? t("users.plan.noSeatSince", { date: dayText(seat.lost_at, i18n.language), reason: t(`users.plan.${seat.lost_reason}`) })
        : t("users.plan.noSeat");
    sentences.push(`${since} ${t("users.plan.getsItBack")}`);
  }
  sentences.push(t("users.plan.change"));

  return (
    <span data-testid="admin-user-plan" className="relative inline-flex">
      <Tooltip text={sentences.join(" ")} placement={placement} tabbable={false}>
        <button
          type="button"
          aria-haspopup="dialog"
          onClick={() => setOpen(true)}
          className={cn(
            "inline-flex h-5 items-center rounded-xl border px-2 text-[11.5px] font-medium whitespace-nowrap hover:ring-2 hover:ring-gain/45 focus-visible:outline-2 focus-visible:outline-gain",
            seatless ? PILL_NO_SEAT : PILL_TONE[current],
            open && cn("ring-2 ring-gain/45", ANCHOR),
          )}
        >
          {t(PLAN_KEY[current])}
        </button>
      </Tooltip>
      {open && <PlanPanel user={user} onClose={() => setOpen(false)} />}
    </span>
  );
}
