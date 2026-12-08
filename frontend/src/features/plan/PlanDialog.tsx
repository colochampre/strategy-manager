import { ArrowRight } from "lucide-react";
import { type KeyboardEvent, type ReactNode, type SyntheticEvent, useId, useLayoutEffect, useRef } from "react";

import { cn } from "@/shared/lib/cn";
import { GAIN_OUTLINE } from "@/shared/ui/button-styles";

/** The prototype's `.btn.sm`: 30 px, 13 px text, on the raised panel colour. */
export const BUTTON_SM =
  "inline-flex h-[30px] items-center gap-2 rounded-lg border border-rule-strong bg-panel-2 px-[11px] text-[13px] font-medium whitespace-nowrap text-ink hover:border-ink-3 focus-visible:outline-2 focus-visible:outline-gain disabled:opacity-50";
/** `.btn.sm.line`: a green outline (L26), as every green button of the app. */
export const BUTTON_SM_LINE = cn(
  GAIN_OUTLINE,
  "inline-flex h-[30px] items-center gap-2 rounded-lg px-[11px] text-[13px] whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gain disabled:opacity-50",
);
/** `.btn.sm.danger`: an outline in the loss colour, for what cancels something. */
export const BUTTON_SM_DANGER =
  "inline-flex h-[30px] items-center gap-2 rounded-lg border border-loss/55 bg-transparent px-[11px] text-[13px] font-medium whitespace-nowrap text-loss hover:bg-loss/10 focus-visible:outline-2 focus-visible:outline-loss disabled:opacity-50";

interface PlanDialogProps {
  title: string;
  /** Escape and the cancel button call it; it is never called while `busy`. */
  onClose: () => void;
  busy: boolean;
  /** What the dialog is for: its confirmation submits the form. */
  onSubmit: () => void;
  children: ReactNode;
}

/**
 * The prototype's `.dlg` (ex25): a 600 px panel with a title and its paragraphs. A native `<dialog>` upgraded to a modal
 * where the browser supports it, as the grace's choice is; Escape closes it unless a request is under way. The children
 * are the body and the footer, which holds the buttons: the first `submit` button of the form confirms.
 */
export function PlanDialog({ title, onClose, busy, onSubmit, children }: PlanDialogProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);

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
    if (!busy) onClose();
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
      aria-labelledby={titleId}
      onKeyDown={handleKeyDown}
      onCancel={handleCancelEvent}
      className="fixed inset-0 m-auto max-h-[calc(100%-2rem)] w-[calc(100%-2rem)] max-w-[600px] overflow-y-auto rounded-[10px] border border-rule bg-panel p-0 text-ink backdrop:bg-ground/80 motion-safe:animate-dialog-in"
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) onSubmit();
        }}
        className="flex flex-col gap-4 p-6"
      >
        <h3 id={titleId} className="m-0 text-[15px] font-semibold text-ink">
          {title}
        </h3>
        {children}
      </form>
    </dialog>
  );
}

/** A paragraph of a dialog (`.dlg .d`). */
export function DialogText({ children }: { children: ReactNode }) {
  return <p className="m-0 text-[13px] leading-normal text-ink-2">{children}</p>;
}

/** The prototype's `.dlg .mv`: where the plan is now, an arrow, where it will be. */
export function MoveBox({ fromLabel, from, toLabel, to }: { fromLabel: string; from: string; toLabel: string; to: string }) {
  return (
    <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-3 rounded-lg border border-rule bg-ground px-3.5 py-3 text-[13px]">
      <div>
        <small className="mb-0.5 block text-xs text-ink-3">{fromLabel}</small>
        <b className="font-medium text-ink">{from}</b>
      </div>
      <ArrowRight aria-hidden="true" className="size-4 text-ink-3" />
      <div>
        <small className="mb-0.5 block text-xs text-ink-3">{toLabel}</small>
        <b className="font-medium text-ink">{to}</b>
      </div>
    </div>
  );
}
