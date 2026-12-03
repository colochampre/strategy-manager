import { useTranslation } from "react-i18next";

import type { TipPlacement } from "@/features/strategies/StrategyTableCells";
import { Tooltip } from "@/shared/ui/Tooltip";

/**
 * The tag a row beyond the plan wears beside its name (PP.4, ex24's `.oop`): dashed and grey, not red or amber, since
 * nothing needs doing now. The tip says what out of plan means: no new positions, closes keep running.
 */
export function OutOfPlanTag({ kind, placement }: { kind: "strategy" | "subscription"; placement: TipPlacement }) {
  const { t } = useTranslation();
  return (
    <Tooltip text={t(`strategies.outOfPlan.tip.${kind}`)} placement={placement}>
      <span className="inline-flex h-5 items-center rounded-[5px] border border-dashed border-rule-strong px-[7px] text-[11.5px] whitespace-nowrap text-ink-2">
        {t("strategies.outOfPlan.tag")}
      </span>
    </Tooltip>
  );
}
