import { useTranslation } from "react-i18next";

import { Tooltip } from "@/shared/ui/Tooltip";

/**
 * The small tag beside a price that reconciliation booked at an estimate (MT.5a): the position was closed at the
 * exchange outside the system, so the close carries the exchange's mark price, not the fill's. Drawn like the other
 * small tags of a row (the fees note, the dry-run tag of a fill), with a tip that says why.
 */
export function EstimatedPriceTag() {
  const { t } = useTranslation();
  return (
    <Tooltip text={t("trades.estimatedPriceTip")} className="ml-2 inline-flex">
      <span className="font-sans text-[11px] text-ink-3">{t("trades.estimatedPrice")}</span>
    </Tooltip>
  );
}
