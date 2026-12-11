import { useId, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { exchangeName } from "@/shared/exchanges/exchange-name";
import { cn } from "@/shared/lib/cn";

/** Where a mark is drawn: a 36 px exchange tab, or the 24 px tile of a label beside the exchange's name. */
export type MarkSize = "tab" | "label";

/** How a mark fills its tile: most are square figures, Bybit's is its letters, Hyperliquid's a ring. */
type Fit = "square" | "wide" | "ring";

interface Mark {
  viewBox: string;
  fit: Fit;
  /** The drawing; `gradientId` is unique to this drawing, for a mark that needs a gradient. */
  draw: (gradientId: string) => ReactNode;
}

const SIZES: Readonly<Record<Fit, Record<MarkSize, string>>> = {
  square: { tab: "size-5", label: "size-3.5" },
  // Bybit's letters are 3 wide for 1 tall: they take the tile's width, not a square box.
  wide: { tab: "w-7.5 h-2.5", label: "w-5.25 h-1.75" },
  // Hyperliquid's ring is its outline, so it takes most of the tile.
  ring: { tab: "size-7.5", label: "size-5.25" },
};

/** Hyperliquid's figure, from the owner's file; drawn scaled into the middle of its ring. */
const HYPERLIQUID_FIGURE =
  "M31.8056 11.727C31.8346 14.3384 31.2881 16.8337 30.2146 19.2178C28.6816 22.6126 25.0063 25.3885 21.6501 22.4337C18.913 20.0254 18.4052 15.1363 14.3044 14.4206C8.87845 13.7629 8.74788 20.0544 5.20315 20.7653C1.2522 21.5681 -0.0583338 14.9235 -0.000302664 11.9059C0.0577284 8.88828 0.860492 4.64717 4.294 4.64717C8.24495 4.64717 8.51092 10.6292 13.5258 10.3052C18.4923 9.96669 18.5793 3.74285 21.8242 1.07826C24.6242 -1.22364 27.9175 0.464096 29.5665 3.23508C31.0947 5.79812 31.7669 8.80606 31.8007 11.727H31.8056Z";

/** OKX's X is five of its logotype's rounded squares; one square's outline, placed at each corner and the centre. */
const OKX_SQUARES: readonly (readonly [number, number])[] = [
  [352.131, 42.305],
  [312.763, 0.002],
  [391.529, 0.002],
  [312.763, 84.604],
  [391.529, 84.604],
];

/**
 * Each exchange's compact mark, from the files the owner chose (exchange-marks, 2026-12-11): Binance's diamond,
 * Bybit's letters as Bybit draws them on a dark ground, OKX's X, BingX's X, KuCoin's K and C with its dot, and
 * Hyperliquid's figure in a ring. OKX's black and Bybit's near-black letters are drawn in the panel's text colour,
 * which the dark panel shows. Colours are the palette's tokens.
 */
const MARKS: Readonly<Record<string, Mark>> = {
  binance: {
    viewBox: "0 0 126.611 126.611",
    fit: "square",
    draw: () => (
      <g className="fill-brand-binance">
        <polygon points="38.171,53.203 62.759,28.616 87.36,53.216 101.667,38.909 62.759,0 23.864,38.896" />
        <rect
          x="3.644"
          y="53.188"
          transform="matrix(0.7071 0.7071 -0.7071 0.7071 48.7933 8.8106)"
          width="20.233"
          height="20.234"
        />
        <polygon points="38.171,73.408 62.759,97.995 87.359,73.396 101.674,87.695 101.667,87.703 62.759,126.611 23.863,87.716 23.843,87.696" />
        <rect
          x="101.64"
          y="53.189"
          transform="matrix(-0.7071 0.7071 -0.7071 -0.7071 235.5457 29.0503)"
          width="20.234"
          height="20.233"
        />
        <polygon points="77.271,63.298 77.277,63.298 62.759,48.78 52.03,59.509 52.029,59.509 50.797,60.742 48.254,63.285 48.254,63.285 48.234,63.305 48.254,63.326 62.759,77.831 77.277,63.313 77.284,63.305" />
      </g>
    ),
  },
  bybit: {
    viewBox: "0 3 87 29",
    fit: "wide",
    draw: () => (
      <>
        <path className="fill-brand-bybit" d="M62.008 25.357V3h4.494v22.357z" />
        <path
          className="fill-ink"
          d="M9.634 31.998H0V9.641h9.247c4.494 0 7.112 2.45 7.112 6.28 0 2.48-1.682 4.083-2.846 4.617 1.39.627 3.168 2.04 3.168 5.024 0 4.175-2.94 6.436-7.047 6.436zm-.743-18.463H4.494v5.15H8.89c1.907 0 2.974-1.036 2.974-2.576 0-1.537-1.067-2.574-2.974-2.574zm.29 9.075H4.495v5.496h4.688c2.037 0 3.005-1.256 3.005-2.764 0-1.507-.97-2.732-3.005-2.732zM30.388 22.83v9.168h-4.462V22.83L19.007 9.641h4.882l4.3 9.012 4.235-9.012h4.881zM50.046 31.998h-9.634V9.641h9.246c4.494 0 7.113 2.45 7.113 6.28 0 2.48-1.682 4.083-2.846 4.617 1.39.627 3.168 2.04 3.168 5.024 0 4.175-2.94 6.436-7.047 6.436zm-.743-18.463h-4.397v5.15h4.397c1.907 0 2.974-1.036 2.974-2.576 0-1.537-1.067-2.574-2.974-2.574zm.29 9.075h-4.688v5.496h4.688c2.038 0 3.006-1.256 3.006-2.764 0-1.507-.968-2.732-3.006-2.732zM80.986 13.536V32h-4.494V13.535H70.48V9.641h16.52v3.894z"
        />
      </>
    ),
  },
  okx: {
    viewBox: "110.3 0 47.3 44.2",
    fit: "square",
    // The source file draws its squares through this scale; it is kept, so the X has the source's proportions.
    draw: () => (
      <g className="fill-ink" transform="scale(0.39972707 0.34817986)">
        {OKX_SQUARES.map(([x, y]) => (
          <path
            key={`${x},${y}`}
            d={`m ${x},${y} h -34.127 c -1.449,0 -2.625,1.2625 -2.625,2.82 v 36.66 c 0,1.5574 1.176,2.82 2.625,2.82 h 34.127 c 1.45,0 2.625,-1.2626 2.625,-2.82 V ${y + 2.82} c 0,-1.5575 -1.175,-2.82 -2.625,-2.82 z`}
          />
        ))}
      </g>
    ),
  },
  bingx: {
    viewBox: "9 22 131.2 105",
    fit: "square",
    draw: (gradientId) => (
      <>
        <defs>
          <linearGradient id={gradientId} x1="17.68" y1="116.45" x2="132.14" y2="32.11" gradientUnits="userSpaceOnUse">
            <stop offset="0" className="stop-brand-bingx" />
            <stop offset=".52" className="stop-brand-bingx-deep" />
            <stop offset="1" className="stop-brand-bingx" />
          </linearGradient>
        </defs>
        <path
          fill={`url(#${gradientId})`}
          d="M140.2,22.33c-25.18-.09-49.79,10.83-66.63,29.47-6.06,6.27-10.1,13.95-14.96,21.06-11.64,15.93-29.81,25.14-49.5,25.13h0v28.65h0c25.17,.1,49.78-10.86,66.63-29.5,6.03-6.27,10.13-13.94,14.96-21.06,11.64-15.91,29.81-25.12,49.5-25.11V22.33h0Z"
        />
        <path
          className="fill-brand-bingx"
          d="M140.2,97.99c-19.68,0-37.86-9.2-49.5-25.11-4.81-7.12-8.92-14.78-14.94-21.06C58.95,33.18,34.3,22.24,9.13,22.35h0v28.65h0c21.8-.11,42.05,11.62,53.01,30.46,3.22,5.62,7.06,10.9,11.45,15.74,16.83,18.63,41.46,29.59,66.63,29.5l-.02-28.7h0Z"
        />
      </>
    ),
  },
  kucoin: {
    viewBox: "0 0 25.4 28",
    fit: "square",
    draw: () => (
      <path
        className="fill-brand-kucoin"
        fillRule="evenodd"
        d="M8.07119266,13.987156 L16.3530275,22.2702752 L21.5805505,17.0427523 C22.5153013,16.2010873 23.9453692,16.2385301 24.8347957,17.1279566 C25.7242222,18.0173831 25.761665,19.447451 24.92,20.3822018 L18.0214679,27.2820183 C17.0948346,28.1933271 15.6086516,28.1933271 14.6820183,27.2820183 L4.72917431,17.3266055 L4.72917431,23.2438532 C4.72917431,24.5497786 3.67051258,25.6084404 2.36458716,25.6084404 C1.05866173,25.6084404 0,24.5497786 0,23.2438532 L0,4.72275229 C0,3.41682687 1.05866173,2.35816514 2.36458716,2.35816514 C3.67051258,2.35816514 4.72917431,3.41682687 4.72917431,4.72275229 L4.72917431,10.64 L14.6807339,0.687155963 C15.6070847,-0.224842783 17.0938328,-0.224842783 18.0201835,0.687155963 L24.9238532,7.58568807 C25.7655182,8.52043892 25.7280754,9.95050679 24.8386489,10.8399333 C23.9492224,11.7293598 22.5191545,11.7668026 21.5844037,10.9251376 L16.3568807,5.69761468 L8.07119266,13.987156 Z M16.3568807,11.62 L16.3568807,11.62 C15.3993388,11.6194804 14.5357937,12.19589 14.1689982,13.0803943 C13.8022027,13.9648986 14.0044094,14.9832652 14.6813101,15.6605334 C15.3582109,16.3378016 16.3764675,16.5405609 17.2611708,16.1742455 C18.145874,15.8079301 18.7227526,14.944698 18.7227526,13.987156 C18.723093,13.3593471 18.4740237,12.7571164 18.0303367,12.3129476 C17.5866497,11.8687789 16.9846896,11.6190561 16.3568807,11.6187156 L16.3568807,11.62 Z"
      />
    ),
  },
  hyperliquid: {
    viewBox: "0 0 48 48",
    fit: "ring",
    draw: () => (
      <>
        <circle
          className="fill-brand-hyperliquid-disc stroke-brand-hyperliquid"
          cx="24"
          cy="24"
          r="21.5"
          strokeWidth="2.4"
        />
        <path className="fill-brand-hyperliquid" transform="translate(11.26 14.56) scale(0.8)" d={HYPERLIQUID_FIGURE} />
      </>
    ),
  },
};

/** Whether the exchange has a compact mark; one without is written by its display name. */
export function hasMark(exchange: string): boolean {
  return Object.hasOwn(MARKS, exchange);
}

interface ExchangeMarkProps {
  exchange: string;
  size: MarkSize;
  /** Added to the mark's own size classes, for example a dimmed opacity. */
  className?: string | undefined;
}

/**
 * An exchange's compact mark, one image whose accessible name is the display name. An exchange with no mark here
 * is written as its display name instead.
 */
export function ExchangeMark({ exchange, size, className }: ExchangeMarkProps) {
  const { t, i18n } = useTranslation();
  const gradientId = useId();
  const name = exchangeName(t, i18n, exchange);
  const mark = MARKS[exchange];
  if (mark === undefined) return <span className={className}>{name}</span>;
  return (
    <svg
      role="img"
      aria-label={name}
      viewBox={mark.viewBox}
      xmlns="http://www.w3.org/2000/svg"
      className={cn("shrink-0", SIZES[mark.fit][size], className)}
    >
      {mark.draw(gradientId)}
    </svg>
  );
}

/**
 * The exchange's name, after its mark in a 24 px tile like the tabs' (exchange-marks S3). The name is the text, so
 * the mark is hidden from assistive technology. An exchange with no mark is its name alone.
 */
export function ExchangeLabel({ exchange }: { exchange: string }) {
  const { t, i18n } = useTranslation();
  const name = exchangeName(t, i18n, exchange);
  if (!hasMark(exchange)) return <span>{name}</span>;
  return (
    <span className="inline-flex items-center gap-2.5">
      <span
        data-mark-tile="true"
        aria-hidden="true"
        className="inline-flex size-6 shrink-0 items-center justify-center rounded-md border border-rule bg-panel"
      >
        <ExchangeMark exchange={exchange} size="label" />
      </span>
      <span>{name}</span>
    </span>
  );
}
