import { useTranslation } from "react-i18next";

import { EXPIRY_LINE_TONE, stateText } from "@/features/strategies/alert-expiry";
import type { AlertExpiry } from "@/features/strategies/alert-expiry";
import { cn } from "@/shared/lib/cn";

/**
 * The state of the alert's date, then what to do and when the app tells (ex13, ex19): "Expires in 5 days." in ink-2,
 * amber from a week out, red once it has passed ("the strategy receives no signals"), and the renewal and notice
 * sentence in the ordinary text.
 */
export function AlertExpiryState({ expiry, className }: { expiry: AlertExpiry; className?: string }) {
  const { t } = useTranslation();
  return (
    <p className={cn("text-xs text-ink-2", className)}>
      <span className={EXPIRY_LINE_TONE[expiry.state]}>{stateText(t, expiry)}</span> {t("strategies.expiry.notice")}
    </p>
  );
}
