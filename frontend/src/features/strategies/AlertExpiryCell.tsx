import { type KeyboardEvent, type SyntheticEvent, useLayoutEffect, useRef, useState } from "react";
import { CalendarDays } from "lucide-react";
import { useTranslation } from "react-i18next";

import { cellText, cellTip, EXPIRY_CELL_TONE, readAlertExpiry } from "@/features/strategies/alert-expiry";
import type { AlertExpiry } from "@/features/strategies/alert-expiry";
import { AlertExpiryState } from "@/features/strategies/AlertExpiryState";
import { useAlertExpiryDraft } from "@/features/strategies/useAlertExpiryDraft";
import type { Strategy } from "@/shared/api/types";
import { cn } from "@/shared/lib/cn";
import { GAIN_OUTLINE } from "@/shared/ui/button-styles";
import { InlineStatus } from "@/shared/ui/InlineStatus";

/** The prototype's `.btn.sm`: 30 px, 13 px text, on the raised panel colour. */
const BUTTON_SM =
  "inline-flex h-[30px] items-center rounded-lg border border-rule-strong bg-panel-2 px-[11px] text-[13px] font-medium text-ink hover:border-ink-3 focus-visible:outline-2 focus-visible:outline-gain disabled:opacity-50";
const BUTTON_SM_GAIN = cn(
  "inline-flex h-[30px] items-center rounded-lg px-[11px] text-[13px] focus-visible:outline-2 focus-visible:outline-gain disabled:opacity-50",
  GAIN_OUTLINE,
);

/** The name the open cell gives itself and the panel anchors to; only one panel is open at a time. */
const ANCHOR = "[anchor-name:--alert-expiry]";
/**
 * The panel hangs under its cell's right edge, as ex13 draws it, through CSS anchor positioning: classes, not an inline
 * style, which the CSP forbids. It flips above the cell where there is no room below. A browser without anchor
 * positioning centres it with a backdrop, as the other dialogs are.
 */
const ANCHORED_PANEL = [
  "fixed inset-0 m-auto w-[calc(100%-2rem)] max-w-80 rounded-[10px] border border-rule-strong bg-panel-2 p-0 text-ink shadow-[0_12px_32px_rgb(0_0_0/0.45)] backdrop:bg-ground/80 motion-safe:animate-dialog-in",
  "supports-[position-anchor:--a]:[position-anchor:--alert-expiry] supports-[position-anchor:--a]:inset-auto supports-[position-anchor:--a]:m-0",
  "supports-[position-anchor:--a]:top-[calc(anchor(bottom)+6px)] supports-[position-anchor:--a]:right-[anchor(right)]",
  "supports-[position-anchor:--a]:[position-try-fallbacks:flip-block] supports-[position-anchor:--a]:backdrop:bg-transparent",
].join(" ");

interface ExpiryPanelProps {
  strategy: Strategy;
  expiry: AlertExpiry;
  onClose: () => void;
}

/**
 * The small panel a cell opens (ex13's `.xpop`): the date, its state, the renewal and notice sentence, and Remove,
 * Cancel and Save. A native `<dialog>` upgraded to a modal where the browser supports it: the table scrolls sideways
 * and would clip a popover, while a modal reaches over it from the top layer, anchored to its cell. Escape and the browser's `cancel` close it without sending
 * anything, as `RegenerateSecretDialog` does.
 */
function ExpiryPanel({ strategy, expiry, onClose }: ExpiryPanelProps) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const draft = useAlertExpiryDraft(strategy.id, strategy.tv_alert_expires_on);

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
    if (!draft.pending) onClose();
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

  return (
    <dialog
      ref={dialogRef}
      aria-label={t("strategies.expiry.dialogLabel", { name: strategy.name })}
      onKeyDown={handleKeyDown}
      onCancel={handleCancelEvent}
      className={ANCHORED_PANEL}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          draft.submit(onClose);
        }}
        className="flex flex-col gap-2.5 p-3.5 text-left text-[12.5px] whitespace-normal text-ink-2"
      >
        <b className="font-medium text-ink">
          {t("strategies.expiry.title")}
        </b>
        <input
          type="date"
          aria-label={t("strategies.expiry.dateLabel", { name: strategy.name })}
          value={draft.draft}
          onChange={(event) => draft.type(event.target.value)}
          className="h-[34px] w-full rounded-lg border border-rule bg-ground px-2.5 text-[13px] text-ink focus-visible:outline-2 focus-visible:outline-gain"
        />
        <AlertExpiryState expiry={expiry} />
        <InlineStatus tone="failure" message={draft.failed ? t("strategies.expiry.failed") : null} />
        <div className="flex justify-between gap-2">
          {expiry.state === "none" ? (
            <span />
          ) : (
            <button type="button" className={BUTTON_SM} onClick={() => draft.clear(onClose)} disabled={draft.pending}>
              {t("strategies.expiry.remove")}
            </button>
          )}
          <span className="flex gap-2">
            <button type="button" className={BUTTON_SM} onClick={cancel} disabled={draft.pending}>
              {t("strategies.expiry.cancel")}
            </button>
            <button type="submit" className={BUTTON_SM_GAIN} disabled={draft.draft === "" || draft.pending}>
              {draft.pending ? t("strategies.expiry.saving") : t("strategies.expiry.save")}
            </button>
          </span>
        </div>
      </form>
    </dialog>
  );
}

/**
 * One row's Expiry cell (MT.1, ex13, L18): the TradingView alert's date as a button that opens its panel. The date is
 * ink-2, amber from a week out, "Expired" in red once it has passed (its words and the days are in the tooltip) and
 * "Load" in the gain tone with none. An archived strategy never changes again, so its date is only read.
 */
export function ExpiryCell({ strategy, testId }: { strategy: Strategy; testId: string }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const expiry = readAlertExpiry(strategy.tv_alert_expires_on, i18n.language);

  if (strategy.archived_at !== null) {
    return (
      <span data-testid={testId} className="text-ink-2">
        {expiry.date ?? "—"}
      </span>
    );
  }
  return (
    <span data-testid={testId} className="relative inline-flex">
      <button
        type="button"
        title={cellTip(t, expiry)}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className={cn(
          "-ml-2 inline-flex h-[26px] items-center gap-1.5 rounded-md border border-dashed border-transparent bg-transparent px-2 whitespace-nowrap hover:border-rule-strong focus-visible:outline-2 focus-visible:outline-gain",
          EXPIRY_CELL_TONE[expiry.state],
          open && ANCHOR,
        )}
      >
        <CalendarDays aria-hidden="true" className={cn("size-[13px] shrink-0", expiry.state === "later" && "text-ink-3")} />
        {cellText(t, expiry)}
      </button>
      {open && <ExpiryPanel strategy={strategy} expiry={expiry} onClose={() => setOpen(false)} />}
    </span>
  );
}
