import { useId } from "react";
import { Check, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { readAlertExpiry } from "@/features/strategies/alert-expiry";
import { AlertExpiryState } from "@/features/strategies/AlertExpiryState";
import { useAlertExpiryDraft } from "@/features/strategies/useAlertExpiryDraft";
import { IconButton } from "@/shared/ui/IconButton";
import { InfoButton, InfoText, useInfoDisclosure } from "@/shared/ui/InfoDisclosure";
import { InlineStatus } from "@/shared/ui/InlineStatus";

/** The webhook panel's own `h2`: the expiry section's title is the same size and style (ex19). */
export const PANEL_HEADING = "font-display text-base font-semibold text-ink";

interface AlertExpirySectionProps {
  strategyId: string;
  /** The saved date (`YYYY-MM-DD`), or none. */
  saved: string | null;
  /** An archived strategy never changes again, so its date is only read. */
  archived: boolean;
}

/**
 * "Vencimiento de la alerta" (MT.1, ex19, L18): the end of the webhook panel, under a dashed rule. The author's date
 * for the TradingView alert, saved with a check and removed with a cross, and its state beneath. It is the same date
 * as the Expiry column of My strategies, saved through the same PATCH.
 */
export function AlertExpirySection({ strategyId, saved, archived }: AlertExpirySectionProps) {
  const { t, i18n } = useTranslation();
  const info = useInfoDisclosure();
  const headingId = useId();
  const draft = useAlertExpiryDraft(strategyId, saved);
  const expiry = readAlertExpiry(saved, i18n.language);

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        draft.submit();
      }}
      className="flex flex-col gap-2 border-t border-dashed border-rule-soft pt-3.5"
    >
      <div className="flex items-center gap-1">
        <h2 id={headingId} className={PANEL_HEADING}>
          {t("strategies.expiry.sectionTitle")}
        </h2>
        <InfoButton disclosure={info} label={t("strategies.expiry.sectionInfo")} />
      </div>
      <InfoText disclosure={info}>
        <p className="text-sm text-ink-2">{t("strategies.expiry.headHint")}</p>
      </InfoText>
      <div className="flex items-center gap-2">
        <input
          type="date"
          aria-labelledby={headingId}
          value={draft.draft}
          disabled={archived}
          onChange={(event) => draft.type(event.target.value)}
          className="h-[38px] w-full max-w-60 rounded-lg border border-rule bg-ground px-3 text-sm text-ink focus-visible:outline-2 focus-visible:outline-gain disabled:opacity-50"
        />
        <IconButton
          submit
          label={t("strategies.expiry.save")}
          icon={Check}
          tone="primary"
          disabled={archived || draft.draft === "" || draft.pending}
        />
        {expiry.state !== "none" && (
          <IconButton
            label={t("strategies.expiry.clear")}
            icon={X}
            disabled={archived || draft.pending}
            onClick={() => draft.clear()}
          />
        )}
      </div>
      <AlertExpiryState expiry={expiry} />
      <InlineStatus tone="failure" message={draft.failed ? t("strategies.expiry.failed") : null} />
    </form>
  );
}
