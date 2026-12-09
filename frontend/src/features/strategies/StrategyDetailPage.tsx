import { Fragment, useEffect } from "react";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router";

import { OpenPositionsSection } from "@/features/positions/OpenPositionsSection";
import { AllowedPairsEditor } from "@/features/strategies/AllowedPairsEditor";
import { ArchiveControl } from "@/features/strategies/ArchiveControl";
import { DeleteStrategyControl } from "@/features/strategies/DeleteStrategyControl";
import { EnablementHistory } from "@/features/strategies/EnablementHistory";
import { EnableToggle } from "@/features/strategies/EnableToggle";
import { useOpenedFromSubscriptions } from "@/features/strategies/opened-from";
import { PAGE_ASIDE } from "@/features/strategies/page-aside";
import { SeatSettings } from "@/features/strategies/SeatSettings";
import { AuthorFigures } from "@/features/strategies/RecordFigures";
import { StrategyCrumbs } from "@/features/strategies/StrategyPageHeader";
import { StopLevelEditor } from "@/features/strategies/StopLevelEditor";
import { AuthorDescription } from "@/features/strategies/StrategyDescription";
import { BackToStrategies, StrategyHeader } from "@/features/strategies/StrategyHeader";
import { StrategyHeaderCard } from "@/features/strategies/StrategyHeaderCard";
import { StrategyPerformance } from "@/features/strategies/StrategyPerformance";
import { StrategySharing } from "@/features/strategies/StrategySharing";
import { TradesTable } from "@/features/strategies/TradesTable";
import { VisibilityControl } from "@/features/strategies/VisibilityControl";
import { ApiError } from "@/shared/api/client";
import { useStrategy } from "@/shared/api/strategies";
import { useWideMain } from "@/shared/layout/AppShell";
import { useExchangeScope } from "@/shared/scope/exchange-store";

/**
 * One strategy. The left column is its header and uptime and its performance (the
 * Overview's ledger line, chart and month grid for this strategy, then the By
 * pair table). Its closed trades are the widest thing on the page, so they are a
 * full-width section under the two-column grid (decision 43, design § F). The webhook block is a disclosure
 * opened from the header (decision: 12f.8 superseded). The settings column holds the share of the pool per
 * trade first, then the allowed-pairs editor, the enable switch, that switch's history and, last, the archive control. The delete control has its
 * own block at the very bottom, below archive (design addendum 9x § H): a
 * different act, never beside the switch.
 *
 * The exchange tabs follow the strategy: once it is loaded, the scope is set to
 * its exchange (design § 15), so the tabs never claim another exchange than the
 * one this page describes. An exchange that has no pool is left alone.
 */
export function StrategyDetailPage() {
  const { t } = useTranslation();
  const { strategyId = "" } = useParams();
  const strategy = useStrategy(strategyId);
  const scope = useExchangeScope();
  const fromSubscriptions = useOpenedFromSubscriptions();
  // The page has an aside, so its main may grow wider (L26); asked from the first render, loading included.
  useWideMain();

  const strategyExchange = strategy.data?.exchange;
  const scopeSelect = scope.status === "ready" ? scope.select : null;
  const scopeExchange = scope.status === "ready" ? scope.exchange : null;
  const scopeKnowsIt = scope.status === "ready" && strategyExchange !== undefined && scope.options.includes(strategyExchange);
  useEffect(() => {
    if (scopeKnowsIt && strategyExchange !== scopeExchange) scopeSelect?.(strategyExchange as string);
  }, [scopeKnowsIt, strategyExchange, scopeExchange, scopeSelect]);

  if (strategy.status === "pending") {
    return (
      <p role="status" className="text-sm text-ink-3">
        {t("strategies.detail.loading")}
      </p>
    );
  }

  if (strategy.status === "error") {
    const missing = strategy.error instanceof ApiError && strategy.error.status === 404;
    return (
      <div className="flex flex-col gap-4">
        <BackToStrategies />
        <p role={missing ? undefined : "alert"} className="text-sm text-ink-2">
          {t(missing ? "strategies.detail.notFound" : "strategies.detail.error")}
        </p>
      </div>
    );
  }

  const subject = strategy.data;
  const crumbs = [
    { label: t("nav.strategies") },
    fromSubscriptions
      ? { label: t("nav.subscriptions"), to: "/strategies" }
      : { label: t("nav.authored"), to: "/strategies/authored" },
    { label: subject.name },
  ];
  return (
    <StrategyCrumbs value={crumbs}>
    <div className="flex flex-col gap-4">
      {/* The title spans both columns, so the settings start level with the header card (L40). */}
      <StrategyHeader strategy={subject} />
      <div className="grid gap-9 lg:grid-cols-[minmax(0,1fr)_25rem]">
        {/* The header card (the description and the figures, S14) and Performance as another author's page draws them (owner, 2026-11-17). */}
        <div className="flex min-w-0 flex-col gap-4">
          <StrategyHeaderCard about={<AuthorDescription key={`description-${subject.id}`} strategy={subject} />}>
            <AuthorFigures strategy={subject} />
          </StrategyHeaderCard>
          {/* Beside the settings, under the header card (L37): its table has the six columns that fit there. */}
          <OpenPositionsSection strategy={subject} />
          {/* Its PnL, return and drawdown are in the header card's figures, so the report draws no second line of them.
              The Performance card carries its own title (L26), so no heading sits above it. */}
          <StrategyPerformance key={subject.id} strategyId={subject.id} ledger={false} />
        </div>
        <aside
          aria-label={t("strategies.detail.settings")}
          className={PAGE_ASIDE}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="font-display text-base font-semibold text-ink">{t("strategies.detail.settings")}</h2>
            <VisibilityControl strategy={subject} />
          </div>
          {/* One key for these: each starts over for another strategy (a code shown once included), and sibling
              keys stay unique. */}
          <Fragment key={subject.id}>
            <StrategySharing strategy={subject} />
            <SeatSettings strategy={subject} />
            <StopLevelEditor strategy={subject} />
          </Fragment>
          <AllowedPairsEditor strategy={subject} />
          <div className="flex flex-col gap-2 border-t border-rule pt-4">
            <div className="flex gap-2">
              <EnableToggle strategy={subject} />
              <ArchiveControl strategy={subject} />
            </div>
            <EnablementHistory strategyId={subject.id} />
          </div>
        </aside>
      </div>
      <TradesTable strategyId={subject.id} currency={subject.settlement_currency} />
      <DeleteStrategyControl strategy={subject} />
    </div>
    </StrategyCrumbs>
  );
}
