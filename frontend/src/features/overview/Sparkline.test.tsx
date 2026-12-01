import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Sparkline } from "@/features/overview/Sparkline";
import type { CurvePoint } from "@/shared/api/types";

/** The drawing's own width (`viewBox="0 0 340 76"`). */
const WIDTH = 340;
/** 2026-09-30 12:00 UTC: a 30-day window runs 2026-08-31 to 2026-09-30. */
const AS_OF = Date.UTC(2026, 8, 30, 12, 0, 0);

function point(date: string, index: number, drawdown = 0): CurvePoint {
  return { date, daily_return: "0", index: String(index), drawdown: String(drawdown) };
}

/** The point each command of `M x,y C c1 c2 x,y ...` arrives at (a curve's control points skipped). */
function coordinates(d: string): Array<[number, number]> {
  return [...d.matchAll(/[MLC]((?:\s*-?[\d.]+,-?[\d.]+)+)/g)].map((m) => {
    const pairs = [...m[1]!.matchAll(/(-?[\d.]+),(-?[\d.]+)/g)];
    const last = pairs[pairs.length - 1]!;
    return [Number(last[1]), Number(last[2])];
  });
}

function line(curve: CurvePoint[]): Array<[number, number]> {
  const { container } = render(<Sparkline curve={curve} origin={null} asOf={AS_OF} days={30} />);
  return coordinates(container.querySelector("path.stroke-gain")?.getAttribute("d") ?? "");
}

describe("Sparkline", () => {
  it("stays flat at 0% until the day before its first close, then carries its last value to today (flat-return-curves S1)", () => {
    // Base 1.0 before the window; closes on 09-20 (+5%) and 09-25 (+10%).
    const drawn = line([point("2026-08-20", 1), point("2026-09-20", 1.05), point("2026-09-25", 1.1)]);

    const [start, eve, first] = drawn;
    expect(start![0]).toBeCloseTo(0, 1);
    // 09-19 is 19 of the window's 30 days in, still at the window's 0%.
    expect(eve![0]).toBeCloseTo((19 / 30) * WIDTH, 1);
    expect(eve![1]).toBeCloseTo(start![1], 6);
    expect(first![0]).toBeCloseTo((20 / 30) * WIDTH, 1);
    expect(first![1]).toBeLessThan(start![1]);
    const last = drawn[drawn.length - 1]!;
    expect(last[0]).toBeCloseTo(WIDTH, 1);
    expect(last[1]).toBeCloseTo(drawn[drawn.length - 2]![1], 6);
  });

  it("is a flat line at 0% for a window with no close", () => {
    const drawn = line([point("2026-08-20", 1.2)]);

    expect(drawn.map(([x]) => x)).toEqual([0, WIDTH]);
    expect(drawn[0]![1]).toBeCloseTo(drawn[1]![1], 6);
  });
});
