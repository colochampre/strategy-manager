import {
  Calendar,
  CircleAlert,
  Clock,
  Coins,
  Copy,
  Gauge,
  Globe,
  KeyRound,
  ListChecks,
  Network,
  Scale,
  Settings2,
  Shield,
  SlidersHorizontal,
  TrendingUp,
  TriangleAlert,
  Wallet,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";

/** Who a recommendation applies to: an exchange, every exchange or network, TradingView, or a payment network. */
export type GuideTag = "binance" | "bybit" | "okx" | "all" | "tradingview" | "tron" | "bsc";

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
  notes?: readonly ("binance" | "bybit" | "okx")[];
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
    tags: ["binance", "bybit", "okx"],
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
    notes: ["binance", "bybit", "okx"],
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
    id: "okxCrypto",
    icon: ListChecks,
    tags: ["okx"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
  },
  {
    id: "okxMode",
    icon: Settings2,
    tags: ["okx"],
    blocks: [
      { kind: "p", key: "p1" },
      { kind: "p", key: "p2" },
    ],
  },
  {
    id: "oneWay",
    icon: SlidersHorizontal,
    tags: ["binance", "bybit", "okx"],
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
    tags: ["binance", "bybit", "okx"],
    blocks: [{ kind: "p", key: "p1" }, { kind: "ul", keys: ["l1", "l2"] }, { kind: "p", key: "p2" }],
  },
  {
    id: "noSubaccount",
    icon: TriangleAlert,
    tags: ["binance", "bybit", "okx"],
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

/** The id of the payments card's title: the Plan view's "Payment guide" opens `/guide#payments` (D25). */
export const PAYMENTS_ANCHOR = "payments";

const TWO_PARAGRAPHS: readonly GuideBlock[] = [
  { kind: "p", key: "p1" },
  { kind: "p", key: "p2" },
];

/**
 * "Sus pagos" (paid plans PP.6, S9): paying a plan, in the order it is done. It expands the four steps of the Plan
 * view's pending payment, whose "Payment guide" button opens the Guide on this card (D25).
 */
export const PAYMENT_ENTRIES: readonly GuideEntry[] = [
  { id: "payNetwork", icon: Network, tags: ["tron", "bsc"], blocks: TWO_PARAGRAPHS },
  { id: "payAddress", icon: Copy, tags: ["all"], blocks: TWO_PARAGRAPHS },
  { id: "payAmount", icon: Scale, tags: ["all"], blocks: TWO_PARAGRAPHS },
  { id: "payShort", icon: CircleAlert, tags: ["all"], blocks: TWO_PARAGRAPHS },
  { id: "payCredit", icon: Clock, tags: ["all"], blocks: TWO_PARAGRAPHS },
];
