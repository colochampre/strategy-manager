import { useEffect, useId, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";

import { AlertExpirySection, PANEL_HEADING } from "@/features/strategies/AlertExpirySection";
import { CopyAction, copyResult } from "@/features/strategies/CopyAction";
import type { Copied } from "@/features/strategies/CopyAction";
import { IssuedWebhookUrl } from "@/features/strategies/IssuedWebhookUrl";
import { RegenerateSecretDialog } from "@/features/strategies/RegenerateSecretDialog";
import { webhookMessage } from "@/features/strategies/webhook-message";
import { SECRET_MASK, webhookUrl } from "@/features/strategies/webhook-url";
import { useRegenerateWebhookSecret } from "@/shared/api/strategies";
import { useWebhookOrigin } from "@/shared/api/webhook-origin";
import { copyText } from "@/shared/lib/clipboard";
import { cn } from "@/shared/lib/cn";
import { IconButton } from "@/shared/ui/IconButton";
import { InfoButton, InfoText, useInfoDisclosure } from "@/shared/ui/InfoDisclosure";

/**
 * A field and its icon button on one row (ex19): the URL's and the message's rows are the same, so the two fields
 * have one width. The field takes what the button leaves; a failure text beside the copy button wraps under them.
 */
const FIELD_ROW = "flex flex-wrap items-start gap-2";
const FIELD = "min-w-0 grow basis-0 rounded-md border border-rule bg-panel px-3.5 py-3";

interface WebhookMessageProps {
  strategyId: string;
  /** The last four characters of the strategy's secret, which the API serves: the rest cannot be read back. */
  secretLast4: string;
  /** An archived strategy's secret cannot be regenerated: the API refuses every change to one. */
  archived: boolean;
  /**
   * The author's TradingView alert date (`YYYY-MM-DD`), or `null` with none: the panel then ends with its expiry
   * section (MT.1, L18). Left out, as for anyone but the author, there is no section.
   */
  alertExpiresOn?: string | null | undefined;
  /** Whether the panel is expanded. Collapsed, a regenerated secret is let go. It stays mounted for the animation. */
  open?: boolean;
}

/**
 * "Connect a TradingView alert": the webhook URL and the alert message for one strategy.
 *
 * The URL carries the strategy's secret masked, as an API key is: `***` and the last four characters, which
 * the API keeps apart. The secret itself is stored only as a hash, so this panel can never read it back: the
 * one time it is drawn is the moment it is issued, by creating the strategy or by "Regenerate secret" here,
 * and that view (`IssuedWebhookUrl`) says it will not be shown again. Regenerating asks first, because the old secret stops working at once. The new secret lives in
 * the one mutation result, which leaves the cache when this view is left or "Done" is pressed; nothing
 * here writes it to storage, to a query key or to the console.
 *
 * Keyed by strategy: moving to another strategy's page starts from the mask rather than carrying a
 * secret across.
 */
export function WebhookMessage(props: WebhookMessageProps) {
  return <WebhookMessageView key={props.strategyId} {...props} />;
}

function WebhookMessageView({ strategyId, secretLast4, archived, alertExpiresOn, open = true }: WebhookMessageProps) {
  const { t } = useTranslation();
  const hintInfo = useInfoDisclosure();
  const maskInfo = useInfoDisclosure();
  const headingId = useId();
  const urlLabelId = useId();
  const messageLabelId = useId();
  const regenerate = useRegenerateWebhookSecret(strategyId);
  const [asking, setAsking] = useState(false);
  const issued = regenerate.data ?? null;

  // Closing the panel lets a regenerated secret go, as unmounting it used to: nothing of it stays in the mutation
  // cache once the panel is collapsed, and opening it again starts from the mask.
  const resetRegenerate = regenerate.reset;
  useEffect(() => {
    if (!open) resetRegenerate();
  }, [open, resetRegenerate]);

  // Read when the block opens, which is when this view mounts. Loading and failing both leave the path alone;
  // only a settled answer says why there is no host.
  const hostRead = useWebhookOrigin();
  const origin = hostRead.status === "success" ? hostRead.data : null;
  const url = webhookUrl(origin, SECRET_MASK);
  const hostNote = hostRead.status === "error" ? "hostError" : hostRead.status === "success" && origin === null ? "hostUnset" : null;
  // Built once per render: what the element prints is what its button is given, with no second assembly.
  const message = webhookMessage(strategyId);

  const [copied, setCopied] = useState<Copied | null>(null);
  const copyMessage = async () => {
    setCopied({ button: "message", ok: await copyText(message), origin });
  };

  const stopAsking = () => {
    regenerate.reset();
    setAsking(false);
  };

  return (
    // Drawn as a card (ex19): open under the header across main, it reads as its own block above the page's grid.
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 rounded-[10px] border border-rule bg-panel px-[22px] py-[18px]"
    >
      <div className="flex flex-col gap-1">
        <div className="flex items-center gap-1">
          <h2 id={headingId} className={PANEL_HEADING}>
            {t("strategies.webhook.title")}
          </h2>
          <InfoButton disclosure={hintInfo} label={t("strategies.webhook.hintInfo")} />
        </div>
        <InfoText disclosure={hintInfo}>
          <p className="text-sm text-ink-2">{t("strategies.webhook.hint")}</p>
        </InfoText>
      </div>
      {issued !== null ? (
        <IssuedWebhookUrl secret={issued} onDone={() => regenerate.reset()} />
      ) : (
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-1">
            <span id={urlLabelId} className="text-xs text-ink-3">
              {t("strategies.webhook.urlLabel")}
            </span>
            <InfoButton disclosure={maskInfo} label={t("strategies.webhook.maskInfo")} />
          </div>
          <InfoText disclosure={maskInfo}>
            <p className="text-xs text-ink-3">{t("strategies.webhook.maskHint")}</p>
          </InfoText>
          <div className={FIELD_ROW}>
            <code
              aria-labelledby={urlLabelId}
              className={cn(FIELD, "break-all font-mono text-xs text-ink-2")}
            >
              {url}
              <span className="tracking-wider text-ink">{secretLast4}</span>
            </code>
            <IconButton
              label={t("strategies.webhook.regenerate")}
              icon={RefreshCw}
              disabled={archived}
              onClick={() => setAsking(true)}
              // At the panel's right edge: a tip opened rightwards would spill past main.
              tip="above-end"
            />
          </div>
          {hostNote !== null && <p className="text-xs text-ink-3">{t(`strategies.webhook.${hostNote}`)}</p>}
        </div>
      )}
      <div className="flex flex-col gap-1">
        <span id={messageLabelId} className="text-xs text-ink-3">
          {t("strategies.webhook.messageLabel")}
        </span>
        <div className={FIELD_ROW}>
          <pre
            role="group"
            aria-labelledby={messageLabelId}
            tabIndex={0}
            className={cn(FIELD, "overflow-x-auto whitespace-pre-wrap break-all font-mono text-xs leading-relaxed text-ink-2")}
          >
            {message}
          </pre>
          <CopyAction
            label={t("strategies.webhook.copyMessage")}
            result={copyResult(copied, "message", origin)}
            onCopy={() => void copyMessage()}
            tip="above-end"
          />
        </div>
      </div>
      {asking && issued === null && (
        <RegenerateSecretDialog
          pending={regenerate.isPending}
          error={regenerate.error}
          onConfirm={() => regenerate.mutate(undefined, { onSuccess: () => setAsking(false) })}
          onCancel={stopAsking}
        />
      )}
      {alertExpiresOn !== undefined && (
        <AlertExpirySection strategyId={strategyId} saved={alertExpiresOn} archived={archived} />
      )}
    </section>
  );
}
