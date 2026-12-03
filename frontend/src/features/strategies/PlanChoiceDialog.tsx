import { Check } from "lucide-react";
import { type KeyboardEvent, type ReactNode, type SyntheticEvent, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { type MyPlan, type SaveChoiceResult, useSaveChoice } from "@/shared/api/my-plan";
import { cn } from "@/shared/lib/cn";
import { dayText } from "@/shared/lib/day-text";
import { GAIN_OUTLINE } from "@/shared/ui/button-styles";

/** The prototype's `.btn.sm`: 30 px, 13 px text, on the raised panel colour. */
const BUTTON_SM =
  "inline-flex h-[30px] items-center rounded-lg border border-rule-strong bg-panel-2 px-[11px] text-[13px] font-medium text-ink hover:border-ink-3 focus-visible:outline-2 focus-visible:outline-gain disabled:opacity-50";
/** Save: ex24 draws it as an outline, as every green button is (L26). */
const BUTTON_SM_SAVE = cn(
  GAIN_OUTLINE,
  "inline-flex h-[30px] items-center rounded-lg px-[11px] text-[13px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gain disabled:opacity-50",
);

const REFUSAL_KEY: Record<Exclude<SaveChoiceResult["kind"], "saved">, string> = {
  notInGrace: "notInGrace",
  notActive: "notActive",
  overTheLimit: "overTheLimit",
  unknown: "unknown",
};

interface PickProps {
  id: string;
  label: string;
  meta: string;
  checked: boolean;
  /** Unchecked and the group is at its limit: the box cannot pass it. */
  full: boolean;
  fullTip: string;
  onToggle: () => void;
}

/** One row of a group (ex24's `.pick`): a box, the name, and since when it is active and whether it holds a position. */
function Pick({ id, label, meta, checked, full, fullTip, onToggle }: PickProps) {
  const blocked = full && !checked;
  return (
    <label
      title={blocked ? fullTip : undefined}
      className={cn(
        "mt-1.5 flex items-center gap-3 rounded-lg border border-rule px-3 py-[9px] text-[13.5px]",
        blocked ? "opacity-55" : "cursor-pointer",
      )}
    >
      <input type="checkbox" id={id} checked={checked} disabled={blocked} onChange={onToggle} className="peer sr-only" />
      <span
        aria-hidden="true"
        className={cn(
          "inline-flex size-4 flex-none items-center justify-center rounded border peer-focus-visible:outline-2 peer-focus-visible:outline-gain",
          checked ? "border-gain bg-gain" : "border-rule-strong bg-ground",
        )}
      >
        {checked && <Check className="size-3 text-ground" strokeWidth={3} />}
      </span>
      <span className="min-w-0 flex-1 text-ink">{label}</span>
      <span className="text-[12.5px] whitespace-nowrap text-ink-3">{meta}</span>
    </label>
  );
}

interface GroupProps {
  title: string;
  limit: number;
  chosen: number;
  children: ReactNode;
}

function Group({ title, limit, chosen, children }: GroupProps) {
  const { t } = useTranslation();
  const headingId = useId();
  return (
    <div role="group" aria-labelledby={headingId}>
      <div className="mb-1.5 flex items-baseline justify-between font-mono text-xs tracking-[0.08em] text-ink-3 uppercase">
        <span id={headingId}>{title}</span>
        <span className={chosen >= limit ? "text-gain-bright" : "text-ink-2"}>
          {t("strategies.grace.dialog.count", { chosen, limit })}
        </span>
      </div>
      {children}
    </div>
  );
}

function toggled(selected: ReadonlySet<string>, id: string): Set<string> {
  const next = new Set(selected);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  return next;
}

interface PlanChoiceDialogProps {
  plan: MyPlan;
  /** The plan the user falls back to, and what it allows. */
  fallback: NonNullable<MyPlan["falls_back_to"]>;
  /** The day things stop opening: the one after the grace ends. */
  stopsOn: string;
  onClose: () => void;
}

/**
 * The dialog that chooses what stays active when the grace ends (ex24): the user's active strategies and subscriptions
 * with boxes that cannot pass the plan's limit, opening with what the server marks as kept (the saved choice, or the
 * oldest). A native `<dialog>` upgraded to a modal where the browser supports it; Escape and Cancel send nothing.
 */
export function PlanChoiceDialog({ plan, fallback, stopsOn, onClose }: PlanChoiceDialogProps) {
  const { t, i18n } = useTranslation();
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const save = useSaveChoice();
  const [strategies, setStrategies] = useState(() => new Set(plan.strategies.filter((row) => row.kept).map((row) => row.id)));
  const [subscriptions, setSubscriptions] = useState(
    () => new Set(plan.subscriptions.filter((row) => row.kept).map((row) => row.id)),
  );
  const fallbackName = t(`users.plan.${fallback.plan.toLowerCase()}`);
  const locale = i18n.language;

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
    if (!save.isPending) onClose();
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
  const submit = () => {
    save.mutate(
      {
        strategies: plan.strategies.filter((row) => strategies.has(row.id)).map((row) => row.id),
        subscriptions: plan.subscriptions.filter((row) => subscriptions.has(row.id)).map((row) => row.id),
      },
      {
        onSuccess: (result) => {
          if (result.kind === "saved") onClose();
        },
      },
    );
  };

  const since = (instant: string, positions: number) => {
    const date = t("strategies.grace.dialog.since", { date: dayText(instant, locale) });
    return positions === 0 ? date : `${date} · ${t("strategies.grace.dialog.openPositions", { count: positions })}`;
  };
  const result = save.data;
  const refusal = save.isError ? "unknown" : result !== undefined && result.kind !== "saved" ? REFUSAL_KEY[result.kind] : null;
  const strategiesFull = strategies.size >= fallback.strategies;
  const subscriptionsFull = subscriptions.size >= fallback.subscriptions;
  const fullTip = (limit: number) => t("strategies.grace.dialog.full", { limit });

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onKeyDown={handleKeyDown}
      onCancel={handleCancelEvent}
      className="fixed inset-0 m-auto max-h-[calc(100%-2rem)] w-[calc(100%-2rem)] max-w-[600px] overflow-y-auto rounded-[10px] border border-rule bg-panel p-0 text-ink backdrop:bg-ground/80 motion-safe:animate-dialog-in"
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!save.isPending) submit();
        }}
        className="flex flex-col gap-4 p-6"
      >
        <h3 id={titleId} className="m-0 text-[15px] font-semibold text-ink">
          {t("strategies.grace.dialog.title", { fallback: fallbackName })}
        </h3>
        <p className="m-0 text-[13px] leading-normal text-ink-2">{t("strategies.grace.dialog.description", { stopsOn })}</p>
        <Group title={t("nav.authored")} limit={fallback.strategies} chosen={strategies.size}>
          {plan.strategies.map((row) => (
            <Pick
              key={row.id}
              id={`choice-strategy-${row.id}`}
              label={row.name}
              meta={since(row.since, row.open_positions)}
              checked={strategies.has(row.id)}
              full={strategiesFull}
              fullTip={fullTip(fallback.strategies)}
              onToggle={() => setStrategies((current) => toggled(current, row.id))}
            />
          ))}
        </Group>
        <Group title={t("nav.subscriptions")} limit={fallback.subscriptions} chosen={subscriptions.size}>
          {plan.subscriptions.map((row) => (
            <Pick
              key={row.id}
              id={`choice-subscription-${row.id}`}
              label={
                row.author_name === null
                  ? row.strategy_name
                  : t("strategies.grace.dialog.bySubscription", { strategy: row.strategy_name, author: row.author_name })
              }
              meta={since(row.since, row.open_positions)}
              checked={subscriptions.has(row.id)}
              full={subscriptionsFull}
              fullTip={fullTip(fallback.subscriptions)}
              onToggle={() => setSubscriptions((current) => toggled(current, row.id))}
            />
          ))}
        </Group>
        {refusal !== null && (
          <p role="alert" className="m-0 text-sm text-loss">
            {t(`strategies.grace.dialog.refused.${refusal}`, { fallback: fallbackName })}
          </p>
        )}
        <div className="flex items-center justify-between gap-3">
          <span className="text-[12.5px] text-ink-3">{t("strategies.grace.dialog.note")}</span>
          <span className="flex gap-2">
            <button type="button" className={BUTTON_SM} onClick={cancel} disabled={save.isPending}>
              {t("strategies.grace.dialog.cancel")}
            </button>
            <button type="submit" className={BUTTON_SM_SAVE} disabled={save.isPending}>
              {save.isPending ? t("strategies.grace.dialog.saving") : t("strategies.grace.dialog.save")}
            </button>
          </span>
        </div>
      </form>
    </dialog>
  );
}
