import { ChevronDown } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { type ReactNode, useId, useState } from "react";

import { cn } from "@/shared/lib/cn";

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
 * (`aria-expanded`, `aria-controls`), so Enter and Space work without any key handling here. The body stays in the
 * document and slides open and shut as the sidebar's groups do; closed, it has no height and is hidden from screen
 * readers and the keyboard (`aria-hidden`, `inert`). Nothing is dismissed or marked read: it is a guide, not an inbox.
 */
export function FoldableItem({ icon: Icon, title, aside, defaultOpen = false, children }: FoldableItemProps) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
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
          <ChevronDown
            aria-hidden="true"
            className={cn(
              "size-4 shrink-0 text-ink-3 transition-transform duration-200 ease-out motion-reduce:transition-none",
              open && "rotate-180",
            )}
          />
        </button>
      </h3>
      {/* The sidebar's slide: the rows go from 0fr to 1fr, so the body opens to its own height. */}
      <div
        id={bodyId}
        aria-hidden={!open}
        inert={!open}
        className={cn(
          "grid transition-[grid-template-rows] duration-200 ease-out motion-reduce:transition-none",
          open ? "grid-rows-[1fr]" : "grid-rows-[0fr]",
        )}
      >
        <div className="overflow-hidden">
          <div className="mr-0 mb-0.5 ml-[30px] max-w-[74ch] pt-2.5 text-[13.5px] leading-[1.6] text-ink-2">{children}</div>
        </div>
      </div>
    </div>
  );
}
