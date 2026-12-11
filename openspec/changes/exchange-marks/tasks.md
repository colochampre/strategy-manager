# Tasks: Exchange marks

Each exchange is drawn with a compact mark that fits a square button, instead of its full logotype (which replaced
owner decision 77's lettering). Branch `feat/exchange-marks`, cut from `main` at `e10dedc8`. Runner: frontend
`npm test`; strict TDD. The approved prototype is `visual/Marks.html`; it is the spec, styles included.

## Specs

- **S1 Each exchange's mark**, from the files the owner chose (2026-12-11):
  - Binance: the diamond of its logo, in Binance yellow.
  - Bybit: its letters as the panel drew them before, in the panel's text colour with the `I` in Bybit orange, taking
    the button's width.
  - OKX: the X of its logo (five rounded squares), in the panel's text colour, because its black does not show on
    the dark panel.
  - BingX: its blue X, with the gradient of its own file.
  - KuCoin: its combined K and C with the dot, in KuCoin green.
  - Hyperliquid: its figure in `#97FCE4` inside a ring of the same colour, the disc inside the ring filled with
    `#072622`. The button around it has the same ground and border as every other.
  - Every colour is a palette token in `index.css`; a gradient's stops take theirs through `@utility` classes.
  - An exchange with no mark (Pionex, or any other) is written by its display name.
- **S2 The exchange tabs are square buttons.** A tab with a mark is a 36 px square (the tabs' former height, border
  and radius) holding the mark alone; its accessible name stays the exchange's display name, and the browser's own
  tip (`title`) names it on hover, because a tip drawn inside the bar would be clipped by the bar's sideways scroll.
  An unselected tab's mark
  is dimmed as before. A tab with only a name is 36 px tall and as wide as its name. This replaces the tabs sharing
  the row's width below `lg` (decision 59): a square neither stretches nor shrinks.
- **S3 The key list and the new key's card** head each exchange with its mark in a 24 px tile and its name written
  beside it. The name is the heading's text, so the mark is hidden from assistive technology.

## Tasks

- [x] EM.1 `ExchangeMark` and `ExchangeLabel` (`shared/exchanges/ExchangeMark.tsx`) replace `ExchangeWordmark`; the
  tabs, the key list and the new key's card use them; the tokens and the display names of OKX, BingX, KuCoin and
  Hyperliquid are added. S1-S3.

## Log

- L1 2026-12-11: the owner chose the source of each mark and approved the prototype after one round on Hyperliquid
  (a ring around the figure; the button's ground the same as the others; only the disc in the dark green).
- L2 2026-12-11: BingX, KuCoin and Hyperliquid are not served yet (`more-venues`); their marks are drawn as soon as
  an exchange of that id appears.
- L3 2026-12-11: reviewed on the fixture server; the owner asked for a tip naming the exchange on each tab. The new
  key button is not drawn there because every exchange served on `main` (Bybit, Binance) already has a key; OKX is
  served from `feat/okx-read`.

## Delivery log

- **2026-12-11, EM.1** (PR #228, merge `62ea96df92fd`): `main` merged into the branch first, its one conflict being
  OKX's display name, added by both sides. Gate after the merge: frontend 202 files / 4,834 tests and `tsc` clean.
  Deployed together with PR #227 (OKX read side) at 14:46 UTC: panel bundle `62ea96df92fd` served and readable, both
  services restarted for #227, no error line since.
