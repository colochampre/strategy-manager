import { useTranslation } from "react-i18next";

import { useMe } from "@/shared/api/me";
import { ExchangeMark, hasMark } from "@/shared/exchanges/ExchangeMark";
import { exchangeName } from "@/shared/exchanges/exchange-name";
import { cn } from "@/shared/lib/cn";
import { useExchangeScope } from "@/shared/scope/exchange-store";

interface ExchangeTabsProps {
  className?: string | undefined;
}

/**
 * The exchange selector of the scoped routes, for anyone signed in. Until the
 * API has said who that is there is nothing to scope, and `GET /pools` would
 * only answer 401, so it renders nothing and asks for nothing; `ShellTopRow` mounts
 * it only on the scoped routes, which is why Settings never reads the scope.
 *
 * The row scrolls sideways and never wraps, so a long exchange list on a phone
 * cannot push the page taller than the viewport.
 *
 * A tab is the exchange's name and nothing else: the state of its key is shown
 * where keys are managed, not here (owner, 2026-11-24).
 *
 * The name is the exchange's own logotype, dimmed on every tab but the selected
 * one, or its capitalised name where there is no logotype (owner decision 77).
 *
 * Every tab is 36 px tall, as tall as the mode badge and the icon buttons beside
 * it, with the rule's border; the selected one is told apart by its background
 * alone. Below `lg` the tabs share the row's whole width; from `lg` they keep
 * their own.
 */
export function ExchangeTabs({ className }: ExchangeTabsProps) {
  const me = useMe();
  if (me.data === undefined) return null;
  return <ExchangeTabsBar className={className} />;
}

function ExchangeTabsBar({ className }: ExchangeTabsProps) {
  const { t, i18n } = useTranslation();
  const scope = useExchangeScope();

  return (
    <nav
      aria-label={t("scope.exchanges")}
      className={cn("flex min-w-0 items-center gap-2 overflow-x-auto", className)}
    >
      {scope.status === "loading" && (
        <p role="status" className="whitespace-nowrap text-xs text-ink-3">
          {t("scope.loading")}
        </p>
      )}
      {scope.status === "error" && (
        <p role="alert" className="whitespace-nowrap text-xs text-loss">
          {t("scope.error")}
        </p>
      )}
      {scope.status === "ready" &&
        scope.options.map((exchange) => {
          const selected = exchange === scope.exchange;
          return (
            <button
              key={exchange}
              type="button"
              aria-pressed={selected}
              // A tab that shows only its mark names the exchange in the browser's own tip: one drawn inside the bar
              // would be clipped, because the bar scrolls sideways.
              title={hasMark(exchange) ? exchangeName(t, i18n, exchange) : undefined}
              onClick={() => scope.select(exchange)}
              className={cn(
                // A tab with a mark is a 36 px square (exchange-marks S2); one with only a name is as wide as it.
                "inline-flex h-9 shrink-0 items-center justify-center rounded-lg border border-rule text-sm transition-colors motion-reduce:transition-none",
                hasMark(exchange) ? "size-9" : "whitespace-nowrap px-4.5",
                selected ? "bg-panel-2 text-ink" : "bg-panel text-ink-3 hover:bg-panel-2 hover:text-ink",
              )}
            >
              <ExchangeMark exchange={exchange} size="tab" className={cn(!selected && "opacity-55")} />
            </button>
          );
        })}
    </nav>
  );
}
