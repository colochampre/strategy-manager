import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ExchangeLabel, ExchangeMark, hasMark } from "@/shared/exchanges/ExchangeMark";

const MARKED = [
  ["binance", "Binance"],
  ["bybit", "Bybit"],
  ["okx", "OKX"],
  ["bingx", "BingX"],
  ["kucoin", "KuCoin"],
  ["hyperliquid", "Hyperliquid"],
] as const;

/** Every class on the mark's drawing that starts with `prefix`, once each, in document order. */
function classesOf(svg: Element | null, prefix: string): string[] {
  const used = [...(svg?.querySelectorAll("[class]") ?? [])]
    .flatMap((node) => (node.getAttribute("class") ?? "").split(" "))
    .filter((name) => name.startsWith(prefix));
  return [...new Set(used)];
}

describe("ExchangeMark: each exchange's compact mark (exchange-marks S1)", () => {
  it.each(MARKED)("draws %s's mark as one image named %s, with no text of its own", (exchange, name) => {
    const { container } = render(<ExchangeMark exchange={exchange} size="tab" />);

    const image = screen.getByRole("img", { name });
    expect([image.tagName.toLowerCase(), container.textContent, hasMark(exchange)]).toEqual(["svg", "", true]);
  });

  it("writes the display name of an exchange with no mark, and draws no image", () => {
    const { container } = render(<ExchangeMark exchange="pionex" size="tab" />);

    expect([container.textContent, screen.queryAllByRole("img"), hasMark("pionex")]).toEqual(["Pionex", [], false]);
  });

  it.each([
    ["binance", ["fill-brand-binance"]],
    ["bybit", ["fill-brand-bybit", "fill-ink"]],
    ["okx", ["fill-ink"]],
    ["bingx", ["fill-brand-bingx"]],
    ["kucoin", ["fill-brand-kucoin"]],
    ["hyperliquid", ["fill-brand-hyperliquid-disc", "fill-brand-hyperliquid"]],
  ])("colours %s through the palette's tokens, never a raw colour", (exchange, fills) => {
    const { container } = render(<ExchangeMark exchange={exchange} size="tab" />);

    const svg = container.querySelector("svg");
    // The one `fill` attribute allowed points at the mark's own gradient; no colour is written on a node.
    const raw = [...(svg?.querySelectorAll("[fill], [stroke], [stop-color], [style]") ?? [])].filter(
      (node) => !/^url\(#/.test(node.getAttribute("fill") ?? ""),
    );
    expect([classesOf(svg, "fill-"), raw.length]).toEqual([fills, 0]);
  });

  it("rings Hyperliquid's figure: a disc in its dark green, outlined in its light green", () => {
    const { container } = render(<ExchangeMark exchange="hyperliquid" size="tab" />);

    const disc = container.querySelector("circle");
    expect(disc).toHaveClass("fill-brand-hyperliquid-disc", "stroke-brand-hyperliquid");
  });

  it("draws BingX's X with its gradient, whose stops are coloured through the palette", () => {
    const { container } = render(<ExchangeMark exchange="bingx" size="tab" />);

    const gradient = container.querySelector("linearGradient");
    const id = gradient?.getAttribute("id") ?? "";
    expect(container.querySelector(`[fill="url(#${id})"]`)).not.toBeNull();
    expect(classesOf(gradient, "stop-")).toEqual(["stop-brand-bingx", "stop-brand-bingx-deep"]);
  });

  it("gives each drawing of BingX its own gradient id, so two on one page never share one", () => {
    const { container } = render(
      <>
        <ExchangeMark exchange="bingx" size="tab" />
        <ExchangeMark exchange="bingx" size="label" />
      </>,
    );

    const ids = [...container.querySelectorAll("linearGradient")].map((node) => node.id);
    expect(new Set(ids).size).toBe(2);
  });

  it.each([
    ["binance", "tab", ["size-5"]],
    ["binance", "label", ["size-3.5"]],
    ["bybit", "tab", ["w-7.5", "h-2.5"]],
    ["bybit", "label", ["w-5.25", "h-1.75"]],
    ["hyperliquid", "tab", ["size-7.5"]],
    ["hyperliquid", "label", ["size-5.25"]],
  ] as const)("sizes %s's mark for a %s: Bybit's letters take the tile's width, Hyperliquid's ring most of it", (exchange, size, classes) => {
    render(<ExchangeMark exchange={exchange} size={size} className="opacity-55" />);

    expect(screen.getByRole("img")).toHaveClass(...classes, "opacity-55");
  });
});

describe("ExchangeLabel: the mark in its tile beside the exchange's name (exchange-marks S3)", () => {
  it("writes the name once, beside a square tile whose mark is hidden from assistive technology", () => {
    const { container } = render(<ExchangeLabel exchange="okx" />);

    const tile = container.querySelector('[data-mark-tile="true"]');
    expect(tile).toHaveClass("size-6", "rounded-md", "border", "border-rule", "bg-panel");
    expect(tile).toHaveAttribute("aria-hidden", "true");
    expect([container.textContent, screen.queryAllByRole("img")]).toEqual(["OKX", []]);
  });

  it("writes the name alone, with no tile, for an exchange with no mark", () => {
    const { container } = render(<ExchangeLabel exchange="pionex" />);

    expect([container.textContent, container.querySelector('[data-mark-tile="true"]')]).toEqual(["Pionex", null]);
  });
});
