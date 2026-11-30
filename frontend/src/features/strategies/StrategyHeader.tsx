import { useId, useState } from "react";
import { Webhook } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import {
  EXPIRY_BUTTON_TONE,
  readAlertExpiry,
  webhookButtonText,
  webhookButtonTip,
} from "@/features/strategies/alert-expiry";
import { EnabledBadge } from "@/features/strategies/StrategyCard";
import { StrategyPageHeader } from "@/features/strategies/StrategyPageHeader";
import { StrategyTitle } from "@/features/strategies/StrategyTitle";
import { WebhookMessage } from "@/features/strategies/WebhookMessage";
import { useMe } from "@/shared/api/me";
import type { Strategy } from "@/shared/api/types";
import { cn } from "@/shared/lib/cn";
import { GAIN_OUTLINE } from "@/shared/ui/button-styles";

interface StrategyHeaderProps {
  strategy: Strategy;
}

/** The way back to the list; the arrow is decoration, so the link's name is the text alone. */
export function BackToStrategies() {
  const { t } = useTranslation();
  return (
    <Link to="/strategies/authored" className="font-mono text-xs text-ink-3 hover:text-ink-2">
      <span aria-hidden="true">← </span>
      {t("strategies.detail.back")}
    </Link>
  );
}

/**
 * The header another author's page draws (owner, 2026-11-17): the way back, the name with its pencil, the status, who
 * wrote it and its dated market; and here the button that opens "Connect a TradingView alert". Its subscribers and
 * capital are AuM's, in the figures under Performance. The block opens as a panel under the header, in the page flow
 * (the JSON is long and has to be selected, so it is not a popover). It is closed by default and, until it is first
 * opened, not mounted. Once opened it stays mounted so it can fold away softly; closed, it is collapsed, invisible
 * and inert, and a regenerated secret that was on screen leaves the mutation cache, so opening it again starts
 * from the placeholder. The button tells the alert's expiry within a week of it (MT.1, L18).
 */
export function StrategyHeader({ strategy }: StrategyHeaderProps) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(false);
  const panelId = useId();
  const me = useMe();
  const archived = strategy.archived_at !== null;
  const expiry = readAlertExpiry(strategy.tv_alert_expires_on, i18n.language);
  // The name the public page signs it with; the reader's own words while they have chosen none.
  const name = me.data?.displayName ?? null;

  return (
    <StrategyPageHeader
      prefix="strategy"
      back={<BackToStrategies />}
      title={<StrategyTitle strategy={strategy} />}
      status={<EnabledBadge enabled={strategy.enabled} archived={archived} testId="strategy-status" />}
      action={
        <button
          type="button"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={() => {
            if (!open) setMounted(true);
            setOpen(!open);
          }}
          // The tooltip gives the alert's date once the button talks about it (ex12, ex19).
          title={webhookButtonTip(t, expiry)}
          // Drawn as New strategy and I have a code (L40): above the aside it read as a quiet button. Within a week of
          // the alert's date it turns amber, and red once the date has passed (L18).
          className={cn(
            "inline-flex h-10 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-4 text-sm",
            GAIN_OUTLINE,
            EXPIRY_BUTTON_TONE[expiry.state],
          )}
        >
          <Webhook aria-hidden="true" className="size-4 shrink-0" />
          {webhookButtonText(t, expiry)}
        </button>
      }
      byline={name === null ? t("strategies.subscriptions.yours") : t("strategies.public.by", { name })}
      market={`${strategy.exchange} · ${strategy.venue} · ${strategy.settlement_currency}`}
      since={strategy.created_at}
    >
      {/* Closed, it takes no room (its row is 0 tall and it is invisible and inert), so the page under the header starts
          where another author's does. It opens and closes with a ~200 ms height and fade under motion-safe only (ex19,
          L18): a grid row from 0fr to 1fr, so the height needs no measuring. Under prefers-reduced-motion it
          appears at once. */}
      <div
        id={panelId}
        inert={!open}
        aria-hidden={open ? undefined : true}
        className={cn(
          "grid motion-safe:transition-[grid-template-rows,opacity,visibility] motion-safe:duration-200 motion-safe:ease-out",
          open ? "visible grid-rows-[1fr] opacity-100" : "invisible grid-rows-[0fr] opacity-0",
        )}
      >
        <div className="min-h-0 overflow-hidden">
          {/* Mounted at the first opening and kept after, so it can fold away; a secret it showed is let go on closing. */}
          {mounted && (
            <div className="pt-2">
              <WebhookMessage
                strategyId={strategy.id}
                secretLast4={strategy.secret_last4}
                archived={archived}
                alertExpiresOn={strategy.tv_alert_expires_on ?? null}
                open={open}
              />
            </div>
          )}
        </div>
      </div>
    </StrategyPageHeader>
  );
}
