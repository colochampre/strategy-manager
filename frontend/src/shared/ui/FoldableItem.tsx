import { ChevronDown, ChevronUp } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { type ReactNode, useId, useState } from "react";

interface FoldableItemProps {
  /** The icon that names the item, left of its title. */
  icon: LucideIcon;
  title: ReactNode;
  /** What sits between the title and the chevron (a pill, the exchange tags); it is read as part of the header. */
  aside?: ReactNode;
  /** Whether it is open when first drawn. The reader's own toggling is not remembered. */
  defaultOpen?: boolean;
  children: ReactNode;
}

/**
 * The prototype's `.gi` (ex17): one folded recommendation. The header is a button that names what it opens
 * (`aria-expanded`, `aria-controls`), so Enter and Space work without any key handling here, and the body is not in
 * the document while the item is closed. Nothing is dismissed or marked read: it is a guide, not an inbox.
 */
export function FoldableItem({ icon: Icon, title, aside, defaultOpen = false, children }: FoldableItemProps) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
  const Chevron = open ? ChevronUp : ChevronDown;
  return (
    <div className="border-t border-rule-soft px-[22px] py-3.5 first:border-t-0">
      <h3 className="text-sm font-normal">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => setOpen((current) => !current)}
          className="flex w-full cursor-pointer flex-wrap items-center gap-x-3 gap-y-2 text-left text-ink focus-visible:outline-2 focus-visible:outline-gain"
        >
          <Icon aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
          <b className="min-w-0 flex-1 font-medium">{title}</b>
          {aside}
          <Chevron aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
        </button>
      </h3>
      {open && (
        <div
          id={bodyId}
          className="mt-2.5 mr-0 mb-0.5 ml-[30px] max-w-[74ch] text-[13.5px] leading-[1.6] text-ink-2"
        >
          {children}
        </div>
      )}
    </div>
  );
}
