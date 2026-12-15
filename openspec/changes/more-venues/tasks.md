# Tasks: More venues

Support for the main centralised and decentralised exchanges beyond Binance and Bybit: BingX, OKX, KuCoin
(centralised) and Hyperliquid (decentralised). Added to the backlog 2026-12-10; not planned or scheduled yet. One venue
per change of its own when it starts, each cut from an up-to-date `main`. Runners: backend `uv run pytest`, frontend
`npm test`; strict TDD.

## Specs

- **S1 A user can trade a strategy on each venue** as on Binance and Bybit today: USDT-M perpetuals, the user's own
  key in the vault, the venue's balance read into the user's pool, openings and closes through the allocation engine,
  a protective stop at the exchange on every live opening, and reconciliation.
- **S2 Every rule that holds on Binance and Bybit holds there** (CLAUDE.md): one key per user and exchange, a key that
  can withdraw is refused, the leverage is set and read back before every live opening, isolated margin, one-way
  position mode, `reduceOnly` on every close, and one exchange account per user (account uniqueness).
- **S3 The privacy policy and the terms name each venue** that handles a user's data, with the versions bumped.

## Tasks

Per venue, in this order; nothing is built for a venue before its probe is recorded, as with Bybit and Binance.

- [ ] MV.1 BingX: started 2026-12-15 in `openspec/changes/bingx/`.
- [x] MV.2 OKX: built in `openspec/changes/okx/` (2026-12-10 to 2026-12-15) and deployed with merge
  `d9dd7256550a`; the probe, decisions D1-D14 and the delivery log are recorded there. The first real
  OKX opening waits for a strategy on OKX.
- [ ] MV.3 KuCoin
- [ ] MV.4 Hyperliquid

Each one:

1. **Probe (read-only, owner-run).** From the VPS, with a key in the vault: the perpetual catalogue (symbol spelling,
   contract types, quantity step, settlement coin), the balance fields that give availability in the coin's own units
   (not a USD valuation), the key's permissions (can it trade, can it withdraw, can that be read at all), the account's
   own id for account uniqueness, the leverage and margin-mode endpoints, the position mode, and how a stop is placed
   and how a fired one reads. Where the published docs and the venue disagree, the venue wins and the difference is
   written down.
2. **Domain and storage.** The exchange in the `Exchange` enum and in every CHECK constraint and pool that names
   exchanges, with a migration rehearsed on a restored copy.
3. **Adapters** through `VenueExchangeRegistry`: balance reader, key inspector, order placement, fills, leverage and
   margin, protective stop, reconciliation. Every symbol crossing a module boundary uses a different spelling on each
   side in tests.
4. **Panel:** the venue in the key form, the IP to allow, the exchange name and its marks.
5. **One real round trip** at the smallest size, recorded with its cost, as the Bybit one was.
6. **Privacy and terms** name the venue; versions bumped.

## Open questions to settle in each probe

What follows is from the venues' public documentation as generally known, not verified against the venues; each
probe confirms or corrects it.

- **Hyperliquid has no API key in the centralised sense.** Orders are signed with a wallet's private key, or with an
  "API wallet" the account authorises, and the account is an on-chain address. What the vault stores, whether an
  authorised API wallet can withdraw (it must not), what identifies the account for account uniqueness, and how a
  user revokes access all need answers before the vault model is touched. Settlement is USDC, not USDT, which is a
  pool currency the system does not have today (rule 5, rule 7).
- **OKX and KuCoin** sign with a passphrase beside the key and the secret, a third credential the vault does not hold
  today. Confirmed for OKX by its probe.
- **KuCoin's futures** run on a separate API host and account from its spot.
- Whether each venue serves residents of Argentina, and its terms for API trading.
