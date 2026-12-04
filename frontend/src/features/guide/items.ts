import { Calendar, Coins, Gauge, Globe, KeyRound, Shield, SlidersHorizontal, TrendingUp, TriangleAlert, Wallet } from "lucide-react";
import type { LucideIcon } from "lucide-react";

/** Who a recommendation applies to: an exchange, every exchange, or TradingView. */
export type GuideTag = "binance" | "bybit" | "all" | "tradingview";

/** One piece of a recommendation's body: a paragraph, or a bulleted list. Each is a key under `guide.items.<id>`. */
export type GuideBlock = { kind: "p"; key: string } | { kind: "ul"; keys: readonly string[] };

export interface GuideEntry {
  /** The key of its texts: `guide.items.<id>.title`, `.p1`, `.l1`, and `.binance` / `.bybit` for a per-exchange note. */
  id: string;
  icon: LucideIcon;
  /** Drawn with the Recommended pill: a recommendation, never an obligation. */
  recommended?: true;
  tags: readonly GuideTag[];
  blocks: readonly GuideBlock[];
  /** The exchanges that have a note of their own under the body (`.gi-v`). */
  notes?: readonly ("binance" | "bybit")[];
}

/**
 * "Su cuenta de exchange" (ex17). The entries go in the order the user acts on them: first the setup, in the order it
 * is done (the sub-account, since the key is created inside it; the key; its IP; then the account's settings), and
 * after it the rules for trading. A new entry takes its place by the same rule, not the end of the list.
 */
export const EXCHANGE_ENTRIES: readonly GuideEntry[] = [
  {
    id: "subaccount",
    icon: Wallet,
    recommended: true,
    tags: ["binance", "bybit"],
    blocks: [{ kind: "p", key: "p1" }, { kind: "ul", keys: ["l1", "l2"] }, { kind: "p", key: "p2" }],
    notes: ["binance", "bybit"],
  },
  {
    id: "key",
    icon: KeyRound,
    tags: ["all"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
    notes: ["binance", "bybit"],
  },
  {
    id: "keyIp",
    icon: Globe,
    recommended: true,
    tags: ["all"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
    notes: ["bybit"],
  },
  {
    id: "oneWay",
    icon: SlidersHorizontal,
    tags: ["binance", "bybit"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
  },
  { id: "isolated", icon: Shield, tags: ["bybit"], blocks: [{ kind: "p", key: "p1" }] },
  { id: "unified", icon: Coins, tags: ["bybit"], blocks: [{ kind: "p", key: "p1" }] },
  {
    id: "samePair",
    icon: TrendingUp,
    tags: ["binance", "bybit"],
    blocks: [{ kind: "p", key: "p1" }, { kind: "ul", keys: ["l1", "l2"] }, { kind: "p", key: "p2" }],
  },
  {
    id: "noSubaccount",
    icon: TriangleAlert,
    tags: ["binance", "bybit"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
  },
];

/** "Sus estrategias" (ex17): for the authors of a strategy. */
export const STRATEGY_ENTRIES: readonly GuideEntry[] = [
  {
    id: "alertsExpire",
    icon: Calendar,
    tags: ["tradingview"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
  },
  {
    id: "stopLeverage",
    icon: Gauge,
    tags: ["all"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
  },
];
