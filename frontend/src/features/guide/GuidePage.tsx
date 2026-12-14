import { useEffect } from "react";
import { Trans, useTranslation } from "react-i18next";
import { useLocation } from "react-router";

import {
  EXCHANGE_ENTRIES,
  type GuideEntry,
  type GuideTag,
  PAYMENT_ENTRIES,
  PAYMENTS_ANCHOR,
  STRATEGY_ENTRIES,
} from "@/features/guide/items";
import { useStrategies } from "@/shared/api/strategies";
import { exchangeName } from "@/shared/exchanges/exchange-name";
import { SERVER_IP } from "@/shared/server-ip";
import { cn } from "@/shared/lib/cn";
import { Card } from "@/shared/ui/Card";
import { FoldableItem } from "@/shared/ui/FoldableItem";
import { PageHeader } from "@/shared/ui/PageHeader";
import { Pill } from "@/shared/ui/Pill";

/** The prototype's `.vt`: a 22 px tag naming the exchange a recommendation applies to, in the exchange's own colour. */
const TAG = "inline-flex h-[22px] items-center rounded-md border border-rule bg-ground px-2 text-xs font-medium whitespace-nowrap";
const TAG_TONE: Record<GuideTag, string> = {
  binance: "text-brand-binance",
  bybit: "text-brand-bybit",
  okx: "text-ink-2",
  all: "text-ink-2",
  tradingview: "text-ink-2",
  tron: "text-ink-2",
  bsc: "text-ink-2",
};

/** The payment networks' tags, named as the Plan view names them. */
const NETWORK_OF_TAG = { tron: "TRON", bsc: "BSC" } as const;

function Tag({ tag, className }: { tag: GuideTag; className?: string }) {
  const { t, i18n } = useTranslation();
  const label =
    tag === "binance" || tag === "bybit" || tag === "okx"
      ? exchangeName(t, i18n, tag)
      : tag === "tron" || tag === "bsc"
        ? t(`plan.network.${NETWORK_OF_TAG[tag]}`)
        : t(tag === "all" ? "guide.tags.all" : "guide.tags.tradingview");
  return <span className={cn(TAG, TAG_TONE[tag], className)}>{label}</span>;
}

/** One recommendation: its icon, title, pill and tags in the header, then paragraphs, lists and per-exchange notes. */
function Recommendation({ entry, open }: { entry: GuideEntry; open: boolean }) {
  const { t } = useTranslation();
  const prefix = `guide.items.${entry.id}`;
  const components = {
    b: <b className="font-medium text-ink" />,
    num: <span className="font-mono tabular-nums" />,
  };
  return (
    <FoldableItem
      icon={entry.icon}
      title={t(`${prefix}.title`)}
      defaultOpen={open}
      aside={
        <>
          {entry.recommended === true && <Pill tone="gain">{t("guide.recommended")}</Pill>}
          <span className="inline-flex flex-wrap gap-1.5">
            {entry.tags.map((tag) => (
              <Tag key={tag} tag={tag} />
            ))}
          </span>
        </>
      }
    >
      <div className="flex flex-col gap-2">
        {entry.blocks.map((block) =>
          block.kind === "p" ? (
            <p key={block.key}>
              <Trans i18nKey={`${prefix}.${block.key}`} components={components} values={{ ip: SERVER_IP }} />
            </p>
          ) : (
            <ul key={block.keys.join()} className="flex list-disc flex-col gap-1 pl-[18px]">
              {block.keys.map((key) => (
                <li key={key}>
                  <Trans i18nKey={`${prefix}.${key}`} components={components} />
                </li>
              ))}
            </ul>
          ),
        )}
      </div>
      {entry.notes !== undefined && (
        <div className="mt-2.5 grid gap-1.5 border-t border-dashed border-rule-soft pt-2.5">
          {entry.notes.map((exchange) => (
            <div key={exchange} className="flex items-baseline gap-2.5">
              <Tag tag={exchange} className="min-w-16 shrink-0 justify-center" />
              <span>{t(`${prefix}.${exchange}`)}</span>
            </div>
          ))}
        </div>
      )}
    </FoldableItem>
  );
}

/** The recommendations of one card; only the first starts open. */
function Recommendations({ entries }: { entries: readonly GuideEntry[] }) {
  // The list runs to the card's edges, as the prototype's `.gl` does: its items bring their own side padding.
  return (
    <div className="-mx-[22px] -mb-[22px]">
      {entries.map((entry, index) => (
        <Recommendation key={entry.id} entry={entry} open={index === 0} />
      ))}
    </div>
  );
}

/**
 * The Guide (MT.1, ex17): recommendations by topic, each foldable. The alert's date is not set here (L18): it lives
 * in the Expiry column of My strategies and in the webhook panel. "Sus estrategias" is for whoever authors a
 * strategy, so it appears once the author's own, non-archived list has one; "Sus pagos" (PP.6) is for everyone.
 * Nothing is dismissed or marked read: it is a guide, not an inbox. Opened at a card's hash, it scrolls to that card:
 * a router navigation does not, as a page load would.
 */
export function GuidePage() {
  const { t } = useTranslation();
  const { hash } = useLocation();
  const strategies = useStrategies(false);
  const author = (strategies.data ?? []).some((strategy) => strategy.archived_at === null);
  useEffect(() => {
    if (hash === "") return;
    document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView();
  }, [hash]);
  return (
    <div className="flex flex-col gap-4">
      <PageHeader crumbs={[{ label: t("nav.guide") }]} title={t("nav.guide")} subtitle={t("pageHeader.guide")} />
      <Card title={t("guide.cards.exchange")} dense>
        <Recommendations entries={EXCHANGE_ENTRIES} />
      </Card>
      {author && (
        <Card title={t("guide.cards.strategies")} dense>
          <Recommendations entries={STRATEGY_ENTRIES} />
        </Card>
      )}
      <Card title={t("guide.cards.payments")} headingId={PAYMENTS_ANCHOR} dense>
        <Recommendations entries={PAYMENT_ENTRIES} />
      </Card>
    </div>
  );
}
