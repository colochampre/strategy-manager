# Tasks: OKX

OKX USDT-margined perpetuals as a third venue beside Binance and Bybit. Task MV.2 of
`openspec/changes/more-venues/`, whose specs S1-S3 apply here unchanged. Branch per PR from an
up-to-date `main`. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

- **S1** A user trades a strategy on OKX as on Binance and Bybit today (more-venues S1).
- **S2** Every rule that holds on Binance and Bybit holds on OKX (more-venues S2).
- **S3** The privacy policy and the terms name OKX, with the versions bumped (more-venues S3).

## Tasks

- [x] OKX.1 Read-only probe (`backend/scripts/check_okx_read.py`), 2026-12-10. Findings below.
- [x] OKX.2 Vault and domain: a passphrase sealed beside the key and the secret, `okx` in the
  `Exchange` enum and in every CHECK constraint that names exchanges; migration rehearsed on a
  restored copy. Built in migration `0063`:
  - The passphrase is a third value in the key's envelope (same data key, same row context),
    stored in `api_passphrase_ciphertext` and `api_passphrase_nonce`.
  - `ck_exchange_credentials_passphrase_sealed_together`: both halves or neither.
  - `ck_exchange_credentials_passphrase_only_okx`: a passphrase exactly on an `okx` row. The
    vault checks the same rule before the user's current key steps down.
  - The seven `ck_<table>_exchange` CHECKs accept `okx`.
  - The downgrade refuses while an OKX key is stored, since the passphrase cannot be written
    again.
  - Nothing serves OKX yet: a key sent for it is answered 404, as for any unserved exchange.
- [x] OKX.3a The read side: a key is saved, inspected and read for its pool. Branch
  `feat/okx-read`.
  - `shared/infrastructure/okx/`: signer (base64 HMAC-SHA256 over timestamp, method, path with
    query and body; ISO millisecond timestamp; passphrase header), transport (the `code`/`msg`/
    `data` envelope, also over 401), GET-only read client, factory. Every client binds the local
    side to `0.0.0.0` (IPv4 only) and sends `strategy-manager/1.0` as its User-Agent. Every venue
    message is redacted (UUID, IPv4, IPv6) before it is kept; a transport failure keeps only the
    exception's class.
  - Key inspector: the balance read (rule 8a), then `account/config`. `perm` maps onto the
    snapshot: no `trade` is read-only, and every token beyond `read_only` and `trade` lands in
    the wallet permissions, which the policy refuses. `uid` is the account id. `50110` and the
    auth codes are `KeyRejected`, the rest `VenueUnreachable`. The account and position modes
    are not judged at save time; they are read before each opening (OKX.3b).
  - `KEY_POLICIES` serves OKX as `SERVER_VERIFIED`, and the vault refuses an OKX key recorded
    as owner-confirmed. `KNOWN_FUTURES_POOLS` gives OKX one `usdt-m/USDT` pool: one trading
    account backs every product in futures mode, as on Bybit.
  - The PUT takes `api_passphrase` (masked like the secret) and answers 422, before any venue
    call, for an OKX key without one or another exchange's key with one.
  - The worker reads an OKX pool's balance (`cashBal` as total, `availBal` as available) in the
    balance sync and the per-job refresh. The sync's reader no longer reads every exchange
    that is not Bybit as Binance; an exchange with no reader raises.
  - No strategy can be created on OKX yet: the pair catalogue does not serve it, and no
    execution adapter is registered.
- [x] OKX.3b Execution through `VenueExchangeRegistry`: account and position modes read before
  each opening, sizing in contracts, leverage set and read back, isolated margin, order
  placement with the stop attached, fills, stop watcher, reconciliation, pair catalogue.
  Built as six units, one PR each from `main`, in this order. Nothing trades on OKX until the
  last one registers the adapter, so each earlier PR merges without changing behaviour.
  - [x] OKX.3b.1 Trade client and instrument rules (`shared/infrastructure/okx/`): the
    instrument (`ctVal`, `lotSz`, `minSz`, `tickSz`, `maxMktSz`, state), mark price,
    positions, leverage read and set, the opening with its stop attached, the reduce-only
    close, the order, fill and algo-order lookups by id, and per-item refusals (`sCode`)
    kept apart from "no such order" (`51603`).
  - [x] OKX.3b.2 Execution adapter (`OkxFuturesExchangeAdapter`, Bybit's shape: the stop rides
    on the opening): symbol spelling, account and position modes checked before each opening,
    sizing in contracts, isolated leverage set and read back, placement, fills by client
    order id, and which refusals are definitive.
  - [x] OKX.3b.3 Stop reading for the stop watcher (`read_stop`, `find_resting_stop`). Delivered
    with OKX.3b.2: both are methods of the same `ExchangePort` adapter, which is incomplete
    without them.
  - [x] OKX.3b.4 Reconciliation readers (positions and fills), contracts back to base.
  - [x] OKX.3b.5 Pair catalogue, mark prices for reconciled closes, and the simulated fee rate
    (the rate moved to OKX.3b.6, D14). The catalogue source is built but not registered.
  - [x] OKX.3b.6 Registration and wiring in `main.py`: OKX becomes tradeable. It registers the
    adapter, the reconciliation readers, the simulated exchange and its fee rate, and the pair
    catalogue source, which is what shows OKX pairs to users.
    - The live adapter is built per user from that user's own vault key, on the job's exit
      stack, as Bybit's is.
    - The reconciled exchanges are now one constant, shared by the market filter and both
      degraded fill-reader sites.
    - The OKX readers take `OkxTradeClient`, because the read-only client has no positions,
      instrument or fills-history calls. They call only those reads.
    - An independent review of the wiring found no blocker. Every guard is generic by exchange:
      the dry-run invariant, the trade-capability refusal, the startup mode guard and stop
      selection through the registry.

  Decisions for OKX.3b:
  - **D1 Sizes stay in the base coin everywhere but at the venue.** `FuturesMarketOrder
    .base_size`, the ledger and every fill keep base units, as on Bybit and Binance. The OKX
    client speaks contracts, and the adapter converts through the instrument at that boundary:
    `contracts = base / ctVal` floored to `lotSz` on the way out, `base = contracts * ctVal` on
    the way back. A close sized from the ledger is then
    whole contracts, because its opening was. Only `linear` USDT-settled instruments whose
    `ctValCcy` is the base coin are served.
  - **D2 Client order ids are the UUID's 32 hex digits** at OKX (`51000` for the dashed 36,
    OKX.4); the adapter maps between the two spellings.
  - **D3 `50123` is a definitive refusal**: the key does not trade that coin (OKX.4). It is
    never retried as ambiguous, and nothing reaches the venue.
  - **D4 The stop rides on the opening** (`attachAlgoOrds`, market stop on the mark price), so
    the adapter is Bybit's shape (`NoAfterFillStop`). A normal close leaves nothing to cancel
    (OKX.6). A fired stop is read by its `algoClOrdId`, then the fills of each `ordIdList`
    entry (OKX.6b).
  - **D5 A position is open when its `pos` is not zero**, never because a row is listed
    (OKX.6).
  - **D6 The simulated fee rate is 0.0005 taker**, read from `trade-fee` (OKX.1) and charged
    on both legs of the real round trip (OKX.6).
  - **D7 The stop's `attachAlgoClOrdId` is the opening's 32 hex digits XOR a fixed mask**
    (`0x5709C0DE…`, repeated to 128 bits). It is found again from the opening's client order id
    alone, never equals it, and nothing extra is stored. The mask must never change: a stop
    placed under an older mask could no longer be found.
  - **D8 Account and position modes refuse with `MarginNotIsolated`**: `acctLv` other than `2`,
    `posMode` other than `net_mode`, and a held position that is not isolated and net. Each has
    its own message; neither mode is ever switched.
  - **D9 A stop that already fired still counts as found** at confirmation (`effective`), so a
    position the stop flattened is not safety-closed. The stop watcher then reports it fired;
    `canceled`, `order_failed` and `51603` read as no longer resting.
  - **D10 Not verified live, as Bybit's `110017` and Binance's `-2022` are not:** the codes read
    as ambiguous (`50001`, `50004`, `50011`, `50013`, `50026`, `50102`, `50112`, `51149`, besides
    a 5xx, a 408, a 429 and no answer at all), and `51169` on a reduce-only close read as the
    position already flat.
  - **D11 The reconciliation readers report `STXUSDT`, never `STX-USDT-SWAP`.** The ledger
    keeps the alert's spelling, and reconciliation matches both sides by `market_key`, which
    strips only `.P` and `_PERP`; OKX's own name would never meet a ledger row. The fill reader
    asks OKX in its spelling and answers in the bare one.
  - **D12 Venue fills are read from `fills-history`** (three months back, where `fills` keeps
    three days), paged newest first with `after` set to the last `billId`, 100 per page, and
    bounded by `max_pages` as on Bybit. Verified live in OKX.6c: `begin`/`end` filter on the
    fill's `ts`, both edges are inclusive, and `after` set to a `billId` pages older.
  - **D13 Mark prices come from public endpoints:** the current mark from `public/mark-price`,
    a past minute's from `market/mark-price-candles` (`bar=1m`, `after` set to the minute's end,
    `limit=1`; `after` returns OLDER records). A candle of any other minute is refused. Verified
    live in OKX.6c: both parse, and the candle returned is the minute asked.
  - **D14 The simulated fee rate waits for the wiring.** The simulated exchanges built at
    startup must match the fee table exactly, and they are built for Bybit and Binance only, so
    OKX's `0.0005` enters the table in OKX.3b.6 together with its simulated exchange.
- [x] OKX.4 Write probe from the VPS: set leverage, place and cancel a resting stop, the
  answers for an unknown client order id; recorded before the round trip. Built as
  `backend/scripts/check_okx_write.py` (PR #230). Run twice on 2026-12-11 from the VPS, on
  `SOL-USDT-SWAP` (mark about 57, isolated 3x).
  - **An OKX key trades only the coins on its own list.** Its trading permission is granted
    per market (Spot & Margin, Perpetuals, Expiry, Options, Events) and then per coin: the
    key's "Crypto" list. With SOL off that list, both stops were refused with `50123` "This
    API Key does not have trading permission for the Crypto", at HTTP 401 (the docs list it
    at 200); with SOL added, the next run placed the stop. `account/config` still read
    `perm: read_only,trade` both times, so `trade` there does not prove a key can trade a
    given pair, and the key inspection (OKX.3a) cannot see that list. The same key set the
    leverage and answered the cancels without SOL on it. OKX's key form does not accept an
    empty list (seen by the owner, creating and editing the key), so no key trades every
    coin. Open for OKX.3b: whether the list can be read over the API.
  - **A resting stop is accepted with no position open.** The conditional sell, `sz` 0.01
    contracts, `reduceOnly`, `slTriggerPx` 39.99 on the `mark`, `slOrdPx` -1, answered
    `code 0` and `sCode 0` with an `algoId` of 19 characters. It rested `state: live`, read
    back `reduceOnly: "true"` (a string), `sz: "0.01"` and `lever: "2"` (the leverage at
    placement), and was found both in `orders-algo-pending` and by its own `algoClOrdId`.
  - It cancelled by `algoClOrdId` with `code 0`. Read by that id right after, it answered
    `51603` "Order does not exist": a cancelled algo order reads exactly like one that never
    existed.
  - `closeFraction: "1"` without `reduceOnly` is refused with `sCode 51328` "closeFraction is
    only available for reduceOnly orders" (`code 1`, empty `msg`). The whole-position stop
    is left to the round trip (OKX.6), where the stop is expected to travel on the opening
    order as `attachAlgoOrds`.
  - The isolated leverage is writable: `set-leverage` to 2x answered `code 0` with
    `posSide: ""`, `leverage-info` read 2x back with `posSide: "net"`, and the restore to 3x
    read back 3x.
  - A client order id that does not exist answers `51603` "Order does not exist" at HTTP 200,
    on the order lookup and on the algo lookup alike, with no rows.
  - A dashed UUID (36 characters) as `clOrdId` is refused with `51000` "Parameter clOrdId
    error" at HTTP 400. The adapter sends the UUID's 32 hex digits.
  - Cancelling an unknown id answers `code 1` and, per row, `sCode 51400` "Order cancellation
    failed as the order has been filled, canceled or does not exist.", on `cancel-order`
    (with `msg` "All operations failed") and on `cancel-algos` (with an empty `msg`). The
    venue does not tell "never existed" from "already done" there.
  - It loads the user's key with its passphrase from the vault (`vault_okx_credentials`) and
    previews by default: GETs only. `--confirm` writes, and never opens a position.
  - It refuses, before any write, an account not in futures mode or not one-way, and one
    holding a position or a resting conditional order on the instrument. A read OKX refuses
    is a refusal too: it answers no rows, which is not "nothing is open".
  - It sets the isolated leverage to another value and reads it back, then puts it back.
  - It places two reduce-only market stops on the mark price, `--distance` (30%) below the
    mark: one sized at `minSz` contracts, one with `closeFraction: "1"`. Each that OKX accepts
    is listed, read by its own client id, cancelled and read again.
  - It asks for a client order id that does not exist on the order and algo lookups and
    cancels, as 32 hex digits and as a dashed UUID (36): OKX documents up to 32 alphanumerics.
  - The leverage is restored and the instrument checked for resting orders and positions
    whatever happened, each step even when the one before it raised; a stop left resting, or
    a check that could not be read, ends the run with CANCEL BY HAND.
  - Every id is printed as its length and every message redacted.
- [x] OKX.5 Panel: OKX in the key form with the passphrase field, the IP to allow and the
  exchange's name are built with OKX.3a (`served-exchanges.json` marks `"passphrase": true`,
  tied to the vault by the drift test). Its mark, the X of its logotype, came with
  `openspec/changes/exchange-marks/` (PR #228).
- [x] OKX.6 One real round trip at the smallest size, recorded with its cost. Built as
  `backend/scripts/check_okx_round_trip.py` (PR #232), before the adapter (OKX.3b) exists, so
  the probe sends the orders itself the way the adapter is expected to. Run once on 2026-12-11
  from the VPS: 0.01 contracts (0.01 SOL) of `SOL-USDT-SWAP` at 3x isolated, the stop at 50.57
  on the mark. It cost **0.0005621 USDT**, the two fees exactly: both legs filled at 56.21,
  and the trading account's `availBal` went from 5.664039395130593 to 5.663477295130593, the
  same 0.0005621.
  - **The opening** answered `sCode 0` "Order placed" and read back by its `clOrdId` as
    `state: filled` (`avgPx`, `accFillSz`, `fee`, `feeCcy`, `lever`), with the stop in its
    `attachAlgoOrds` under our `attachAlgoClOrdId` and an `attachAlgoId` of its own. Its fill
    was there on the first read of `/api/v5/trade/fills?ordId=`.
  - **The fee is in USDT on both legs**, `-0.00028105` each: 0.0005 taker on 0.5621 USDT of
    notional, negative as a charge. The size in contracts is untouched by fees, so a close
    sized from the opening equals it, as on Bybit.
  - **A fill says whether it opened or closed**: `subType` `1` on the opening, `2` on the close
    (`fillPnl` 0 on both here). `fillMarkPx` and `fillIdxPx` come with every fill.
  - **The attached stop rests as an ordinary conditional order** once the opening fills: found
    in `orders-algo-pending?ordType=conditional` and by `GET order-algo?algoClOrdId=` with the
    `attachAlgoClOrdId` we sent, `side: sell`, `reduceOnly: "true"`, `sz` the position's
    0.01 although none was sent for it, `slTriggerPxType: mark`, `state: live`, `lever: 3`.
    Nothing rested under `oco`.
  - **The position** read `pos: "0.01"` in contracts, `avgPx` 56.21, `margin`
    0.1873666666666667 (the notional over 3), `liqPx` 37.65, `mgnMode: isolated`, and a
    `realizedPnl` that already holds the opening fee.
  - **Availability with margin held**: `availBal`, `availEq` and `cashBal` all fell by the
    margin plus the fee (5.664039395 to 5.476391678), while `frozenBal` and `isoEq` rose by
    the margin and `eq` stayed put. So `availBal` already excludes an isolated position's
    margin, and it is the pool's availability as `free - debts` is on Pionex.
  - **The close**, a reduce-only market sell of `pos`, filled at once. **The attached stop was
    gone** from the pending list as soon as the position was flat, so on OKX too a normal close
    leaves nothing to cancel.
  - **A flat position is still listed**: after the close `account/positions?instId=` answered a
    row with `pos: "0"`, the same `posId` and most fields empty. A reader must take `pos`, never
    the presence of a row, as "a position is open".
  - It previews by default (GETs only); `--confirm` trades. It refuses before any order an
    account in another mode or holding anything on the instrument (an unreadable list counts),
    a size that is not whole lots from `minSz` or above 2 USDT of notional, and a stop past
    liquidation at the leverage the instrument holds, which it never changes.
  - It opens `minSz` contracts long at market, isolated, with a market stop on the mark price
    attached (`attachAlgoOrds`, 10% below the mark by default), and reads the opening and its
    fills by client order id, the position, the availability with margin held, and where the
    attached stop rests.
  - It closes the whole position reduce-only at market, reads the close's fills, records
    whether the attached stop is gone once flat, and reports both fees plus the price move
    beside what the balance moved.
  - Whatever fails after the opening, what is open is closed and then, only once flat, every
    stop left is cancelled; a position still open fails the run with CLOSE BY HAND.
- [x] OKX.6b A stop that fires on the mark price, and how it reads once fired: built as
  `backend/scripts/check_okx_stop.py` (PR #234). Run once on 2026-12-11 from the VPS: 0.01
  SOL long at 56.19, the stop at 56.09 on the mark. It fired 236 seconds after the opening
  and filled at 56.10. The trip cost **0.00146145 USDT**, the two fees (0.00056145) plus the
  0.09 move on 0.01 SOL, and `availBal` moved by exactly that.
  - **A fired stop stays readable by its own `algoClOrdId`**, unlike a cancelled one, which
    reads `51603` (OKX.4). Both `order-algo?algoClOrdId=` and `orders-algo-history` answered
    `state: effective`, `actualSide: sl`, `actualSz: 0.01`, a `triggerTime`, and the order it
    placed, as `ordId` and as the one entry of `ordIdList`.
  - **The order the stop placed** is a reduce-only market sell (`source: 7`), read by that
    `ordId`, with a 20-character `clOrdId` of OKX's own; it carries the stop's `algoClOrdId`
    and `algoId`, so it can be traced back to the stop. `state: filled`, `pnl: -0.0009`.
  - **Its fill** was there on the first read by `ordId`: `subType: 2` (a close), `fee`
    `-0.0002805` in USDT, `fillPnl` `-0.0009`, `fillMarkPx` 56.10.
  - So the stop watcher can go from the stop it placed to its fills with two reads, without
    matching by time or size: the algo order by `algoClOrdId`, then the fills of each
    `ordIdList` entry.

  What it does: it opens
  `minSz` contracts long with the stop attached 0.15% under the mark, polls the position
  every 10 seconds for up to 15 minutes, and once flat reads the conditional order in
  `orders-algo-history`, the order ids it names (`ordIdList`) and their fills, and the cost.
  It never closes over a fired stop; one that has not fired in time is closed at market and
  the run ends STOP DID NOT FIRE (exit 2). Guards and cleanup are the round trip's, now shared
  through `Trader` in `check_okx_round_trip.py`.
- [x] OKX.6c History probe (`backend/scripts/check_okx_history.py`), GET-only, before OKX.3b.6
  wires the readers. It checks D12 and D13 against the venue:
  - that `fills-history` drops fills outside `begin`/`end`, and whether a fill exactly at
    either edge is kept;
  - that `after` set to a `billId` pages older;
  - that the public catalogue, mark price and mark-price candle parse.

  It uses the OKX.6 and OKX.6b fills on SOL. Exit 0 means all passed, 1 that a check failed,
  and 2 that there were too few fills to tell.

  Run on the VPS on 2026-12-14 at `main` `a6be1251`: every check passed (exit 0).
  - **Catalogue.** The public listing served SOLUSDT among 552 USDT perpetuals.
  - **Mark price.** It read 56.96. The candle five minutes back closed at 56.82, for the minute
    asked.
  - **Fills.** `fills-history` returned the four SOL fills of OKX.6 and OKX.6b over a 90-day
    window, newest first: `subType` 1 for the openings and 2 for the closes, 0.01 contracts
    each, and a negative fee in USDT on every leg.
  - **Edges.** Both are inclusive: a fill exactly at `begin` or at `end` is kept, and one 1 ms
    outside is dropped.
  - **Paging.** With `limit=1`, `after` set to the newest fill's `billId` returned the next
    older fill.
- [x] OKX.8 Guide: OKX among the guide's exchanges, with it the key's note that its "Crypto"
  list must hold the coin of every pair the user's subscribed strategies trade, or OKX
  refuses those orders (OKX.4). Delivered with OKX.3b: until OKX executes, the guide's
  recommendations do not apply to it.
  - **Tagged OKX:** sub-account, no sub-account, two strategies on one pair, one-way mode.
  - **Not tagged:** isolated margin, which on OKX is per order, and the unified account,
    which is Bybit's own.
  - **The key item** gains an OKX note about the passphrase.
  - **Two new OKX items:** the Crypto list, and Futures account mode with Net positions.
- [x] OKX.7 Privacy policy and terms name OKX; versions bumped (privacy `2026-12-10-draft-18`:
  the passphrase stored with the key and OKX's account id beside Bybit's; terms
  `2026-12-10-draft-4`: OKX among the exchanges). Built with OKX.3a, because that is when a
  user can first save an OKX key.

## Probe findings (verified live 2026-12-10)

Run from the VPS against one main account with about 5.66 USDT, through a key with read and
trade permission bound to the VPS's IPv4 address. The vault cannot hold an OKX key before
OKX.2, so this probe reads the key from the terminal, stores nothing and prints which key it
signs as; every later probe loads from the vault.

**Reaching the API**

- `https://www.okx.com` is the host. `my.okx.com` and `app.okx.com` answer `50119` "API key
  doesn't exist" for the same key.
- Cloudflare in front of OKX refuses Python's default `urllib` User-Agent with HTTP 403, error
  code 1010, on public and signed paths alike, with an HTML body. An explicit User-Agent passes.
  Whether httpx's default one is refused is not checked; the adapter sends its own either way.
- The VPS reaches OKX over IPv6 by default, and a key bound to the IPv4 address is then refused
  with `50110` (IP not in the key's whitelist). The adapter connects over IPv4 only, so the panel
  keeps naming one address to allow.
- Some error messages echo the API key and the caller's IP verbatim. Nothing may log an OKX
  error message unredacted.
- Clock skew from the VPS was about -120 ms.

**Catalogue (public)**

- 564 perpetuals, 549 of them USDT-settled `linear`; the rest are coin-margined `inverse`.
- A fourth spelling of a symbol: `STX-USDT-SWAP`.
- **Size is in contracts, not in the base coin.** Each instrument has its own contract value
  (`ctVal`, in `ctValCcy`): BTC 0.01 BTC, SOL 1 SOL, STX 10 STX. So
  `contracts = granted * leverage / price / ctVal`, floored to `lotSz`, at least `minSz`.
  Forgetting `ctVal` opens ten times the reservation on STX and a hundredth of it on BTC.
- The smallest order is `minSz * ctVal * price`: about 0.59 USDT on SOL, 0.21 on STX, 4.74 on
  BTC at the time; half of the linear perpetuals open with 1 USDT or less.

**Account (signed, `GET /api/v5/account/config`)**

- `acctLv` is the account mode. `1` (spot) cannot trade perpetuals: `max-avail-size` answered
  `51010` "You can't complete this request under your current account mode". After switching to
  futures mode by hand it read `2` and the same call answered.
- `posMode` read `long_short_mode` (hedged), with one leverage per side, and `net_mode` after
  switching to one-way by hand, with a single `posSide: net` leverage per margin mode.
- Both modes are read, never switched, as with Bybit's margin mode: an account in another mode
  refuses every opening.
- `perm` names the key's permissions: `read_only,trade`. The "Transfer" option shown when
  creating a key does not appear in it. A key that can withdraw is refused by reading this field,
  so capability is read from the venue as on Bybit.
- `uid` (18 digits) equalled `mainUid` on a main account. It identifies the account for account
  uniqueness, as Bybit's `userID` does.
- `settleCcy` read `USDC`; it does not govern USDT-settled perpetuals.

**Balance (`GET /api/v5/account/balance?ccy=USDT`)**

- In spot mode `availEq` was empty; in futures mode it equalled `availBal`, `cashBal` and `eq`
  (5.664 USDT).
- `eqUsd` and `totalEq` (5.659) are a USD valuation and are not availability, as on Bybit.
- The funding account (`/api/v5/asset/balances`) held 0: the funds were already in the trading
  account.
- `max-avail-size` for SOL isolated answered `availBuy` and `availSell` equal to `availBal`.
- Which field drops when an isolated position holds margin is not observed yet (no position).

**Fees (`GET /api/v5/account/trade-fee`)**: `takerU` -0.0005 and `makerU` -0.0002. A negative
rate is a charge.

## Not verified yet

Leverage, the attached stop, fills, fees, availability and the unknown client order id were
seen in OKX.4 and OKX.6; a stop firing on the mark price, and how it reads once fired, in
OKX.6b. Still open:

- Whether a key's "Crypto" list can be read over the API (OKX.4).

## Delivery log

- **2026-12-10, OKX.1** (PR #224, merge `3817af27`): the read-only probe and its findings. No
  deploy: documentation and a script only.
- **2026-12-10, OKX.2** (PR #225, merge `3a6aee2bf73b`): the passphrase in the vault and `okx` in
  the schema, migration `0063`.
  - Rehearsed on a copy restored from a fresh backup. The upgrade took 628 ms and left every
    stored row the same. The two CHECKs refused an OKX key without a passphrase and a Bybit key
    with one, and accepted an OKX key with its passphrase. The downgrade refused while an OKX key
    was stored and changed nothing. Without one it ran, and the upgrade ran again, rows the same
    each time. The copy and its dump were deleted.
  - Deployed 19:47 UTC: a backup first, production migrated to `0063` (2 columns, 2 CHECKs, 7
    exchange CHECKs naming `okx`, no key with a passphrase), both services restarted and active,
    no error line since. Active keys unchanged (binance 2, bybit 1). No panel change; the panel
    still serves `16552a0cf152`.
- **2026-12-11, OKX.3a and OKX.7** (PR #227, merge `6b9590a4`): the read side and the legal texts,
  deployed together with PR #228 (exchange marks) as merge `62ea96df92fd`.
  - Gate: backend `pytest` exit 0, `ruff` and `mypy src` clean; frontend 202 files / 4,816 tests
    and `tsc` clean. An independent verifier found no blockers. The key form was reviewed on the
    fixture server; no real key was saved.
  - Deployed 14:46 UTC, 166 minutes into the 4h candle: no migration (production and the code
    head at `0063`), legal versions terms `2026-12-10-draft-4` and privacy
    `2026-12-10-draft-18`, both services restarted and active. Panel bundle `62ea96df92fd`
    (SHA-256 `66c97dce…967da67`, built from a clean worktree of `origin/main`) served and
    readable; `/`, `/exchanges`, `/privacy` and `/terms` answer 200, `PUT /api/credentials/okx`
    without identity 401, and no ERROR, CRITICAL or Traceback line since the restart.
  - After the deploy the owner saved an OKX key from the panel, with its passphrase. The save is
    the first live run of the production path: signed reads from the VPS over IPv4 with the
    explicit User-Agent, the balance read, then `account/config` read for `perm` and `uid`, and
    the key accepted by the server-verified policy. That key is in the vault for the probes of
    OKX.4.
- **2026-12-15, OKX.3b, OKX.6c and OKX.8** (PRs #236 to #242, last merge `d9dd7256550a`): the trade
  client, the execution adapter, the reconciliation readers, the catalogue and mark prices, the
  history probe and its run, then the wiring and the guide. None of them was deployed on its
  own: before #242 nothing in production could open or hold an OKX position, so the earlier
  code went live with it.
  - Gate for #242: backend `pytest` exit 0 by folder, `ruff` and `mypy src` clean; frontend 201
    of 202 files and 4,834 of 4,835 tests, `tsc` clean. The one failure,
    `StrategyHeader.test.tsx` "shows the expiry section to the author", fails on `main` without
    this change too. An independent verifier found no blockers.
  - Deployed 14:18 UTC, 138 minutes into the 4h candle: no migration (production and the code
    head at `0063`), one active OKX key, both services restarted and active. Panel bundle
    `d9dd7256550a` (SHA-256 `d1cda12b…e8a5442`, built from a clean worktree of `origin/main`)
    served and readable; `/` and `/guide` answer 200. The worker's startup line lists
    `okx=0.0005` among the simulated exchanges; no OKX warning or error, and no ERROR,
    CRITICAL or Traceback line since the restart.
  - From this deploy OKX executes for a LIVE user whose key can trade. No real OKX opening has
    run through the production path yet.
