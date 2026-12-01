import { useQuery } from "@tanstack/react-query";

import { ApiError, apiFetch } from "@/shared/api/client";
import type { PoolOpenings } from "@/shared/api/types";

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

/**
 * The six counts the panel reads. A body that is not six whole counts must read as an error: a zero drawn from a
 * failed read would say "no opening was skipped" about a pool whose data simply did not arrive.
 */
function isPoolOpenings(value: unknown): value is PoolOpenings {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const body = value as Record<string, unknown>;
  return (
    isCount(body.total) &&
    isCount(body.skipped) &&
    isCount(body.capital) &&
    isCount(body.below_minimum) &&
    isCount(body.overlap) &&
    isCount(body.other)
  );
}

/** `GET /api/openings/pools/{exchange}/{venue}/{ccy}`: the openings that reached the caller's subscriptions in one pool. */
export async function fetchPoolOpenings(exchange: string, venue: string, currency: string): Promise<PoolOpenings> {
  const path = [exchange, venue, currency].map(encodeURIComponent).join("/");
  const body = await apiFetch<unknown>(`/openings/pools/${path}`);
  if (!isPoolOpenings(body)) {
    throw new ApiError(200, {
      detail: "Unexpected response shape from GET /openings/pools: expected the counts of a pool's openings",
    });
  }
  return body;
}

const OPENINGS_STALE_MS = 60_000;

/** Query key `['openings','pool',ex,venue,ccy]`. */
export function usePoolOpenings(exchange: string, venue: string, currency: string) {
  return useQuery({
    queryKey: ["openings", "pool", exchange, venue, currency] as const,
    queryFn: () => fetchPoolOpenings(exchange, venue, currency),
    staleTime: OPENINGS_STALE_MS,
  });
}
