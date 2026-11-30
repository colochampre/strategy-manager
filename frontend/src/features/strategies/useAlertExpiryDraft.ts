import { useState } from "react";

import { useSetStrategyAlertExpiry } from "@/shared/api/strategies";

/**
 * The date an author is typing for one strategy's TradingView alert, and the two ways to save it: the typed day, or
 * none (which clears it). Both go through `useSetStrategyAlertExpiry`, so the table's panel and the webhook panel
 * send the same PATCH. The draft follows the saved date whenever the server's changes (after a save, or a refetch),
 * and a typed day clears a refusal that was shown.
 */
export function useAlertExpiryDraft(strategyId: string, saved: string | null | undefined) {
  const save = useSetStrategyAlertExpiry(strategyId);
  const [draft, setDraft] = useState(saved ?? "");
  const [seen, setSeen] = useState(saved);
  if (seen !== saved) {
    setSeen(saved);
    setDraft(saved ?? "");
  }

  return {
    draft,
    type: (day: string) => {
      save.reset();
      setDraft(day);
    },
    /** Back to the saved date, with any refusal forgotten: the panel was closed or opened again. */
    revert: () => {
      save.reset();
      setDraft(saved ?? "");
    },
    pending: save.isPending,
    failed: save.isError,
    submit: (onSaved?: () => void) => {
      if (draft === "" || save.isPending) return;
      save.mutate(draft, onSaved === undefined ? undefined : { onSuccess: onSaved });
    },
    clear: (onSaved?: () => void) => {
      if (save.isPending) return;
      save.mutate(null, onSaved === undefined ? undefined : { onSuccess: onSaved });
    },
  };
}
