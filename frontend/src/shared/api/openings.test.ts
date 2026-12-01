import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import { fetchPoolOpenings } from "@/shared/api/openings";
import { lock, unlock } from "@/test/harness";

const BODY = { total: 42, skipped: 3, capital: 1, below_minimum: 1, overlap: 1, other: 0 };

function respond(body: unknown, status = 200) {
  const fetchMock = vi.fn((_input: RequestInfo | URL) =>
    Promise.resolve({ ok: status < 400, status, json: () => Promise.resolve(body) } as Response),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(unlock);
afterEach(() => {
  vi.unstubAllGlobals();
  lock();
});

describe("fetchPoolOpenings", () => {
  it("asks for the pool's own path, each part encoded", async () => {
    const fetchMock = respond(BODY);

    await fetchPoolOpenings("bybit", "usdt-m", "USDT");

    expect(String(fetchMock.mock.calls[0]?.[0])).toMatch(/\/openings\/pools\/bybit\/usdt-m\/USDT$/);
  });

  it("returns the six counts as sent", async () => {
    respond(BODY);

    expect(await fetchPoolOpenings("bybit", "usdt-m", "USDT")).toEqual(BODY);
  });

  it("reads a body with no count for a share below the minimum as an error", async () => {
    const { below_minimum: _, ...withoutIt } = BODY;
    respond(withoutIt);

    await expect(fetchPoolOpenings("bybit", "usdt-m", "USDT")).rejects.toBeInstanceOf(ApiError);
  });

  it("reads a body that is not six whole counts as an error, never as a zero", async () => {
    respond({ ...BODY, skipped: "3" });
    await expect(fetchPoolOpenings("bybit", "usdt-m", "USDT")).rejects.toBeInstanceOf(ApiError);

    respond({ total: 1 });
    await expect(fetchPoolOpenings("bybit", "usdt-m", "USDT")).rejects.toBeInstanceOf(ApiError);

    respond({ ...BODY, other: 1.5 });
    await expect(fetchPoolOpenings("bybit", "usdt-m", "USDT")).rejects.toBeInstanceOf(ApiError);
  });

  it("throws on a failing status", async () => {
    respond({ detail: "boom" }, 500);

    await expect(fetchPoolOpenings("bybit", "usdt-m", "USDT")).rejects.toBeInstanceOf(ApiError);
  });
});
