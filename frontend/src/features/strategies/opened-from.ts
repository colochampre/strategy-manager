import { useLocation } from "react-router";

/**
 * The navigation state a link from My subscriptions passes, so the strategy's page names that list in its breadcrumb
 * instead of Explore or My strategies. A page opened any other way (Explore, a shared link, a reload of either) keeps
 * its own list.
 */
export const FROM_SUBSCRIPTIONS = { from: "subscriptions" } as const;

export function useOpenedFromSubscriptions(): boolean {
  const state: unknown = useLocation().state;
  return typeof state === "object" && state !== null && "from" in state && state.from === FROM_SUBSCRIPTIONS.from;
}
