# Strategy Manager

Personal web app that manages TradingView strategies and executes their webhook
signals directly against the Pionex API, replacing Pionex signal bots so that
capital is no longer locked per bot.

## The problem this solves

Pionex bots require assigning a fixed share of account capital per bot, locked
for that bot's exclusive use. With several strategies signalling alternately,
each one can only push the account with its own fraction while the rest sits
idle. This app lets every strategy compete for up to 100% of *available*
capital instead.

## Commands

| Task | Command |
| --- | --- |
| Backend tests | `cd backend && uv run pytest` |
| Backend lint | `cd backend && uv run ruff check .` |
| Backend typecheck | `cd backend && uv run mypy src` |
| Backend dev server | `cd backend && uv run uvicorn strategy_manager.main:app --reload` |
| Worker process | `cd backend && uv run python -m strategy_manager.worker` |
| Migrations | `cd backend && uv run alembic upgrade head` |
| Frontend tests | `cd frontend && npm test` |
| Frontend typecheck | `cd frontend && npm run lint` |
| Frontend dev server | `cd frontend && npm run dev` |

## Stack

- **Backend:** FastAPI, Python 3.12 (pinned via uv), SQLAlchemy 2.0 async,
  Alembic, PostgreSQL 17, pytest, ruff, mypy strict.
- **Frontend:** Vite 6, React 19, TypeScript strict, Tailwind 4, TanStack Query,
  Zustand, react-i18next (EN/ES), lucide-react, Vitest. Charts are drawn as
  plain SVG (`frontend/src/shared/charts`), with no chart library.
- **Job queue:** PostgreSQL `FOR UPDATE SKIP LOCKED`. No Redis, no Celery.
- **Database:** the local `postgresql-x64-17` Windows service. `docker-compose.yml`
  exists only as an alternative for machines without it.

## Architecture

Modular monolith, hexagonal per module, screaming at the top level:

```
backend/src/strategy_manager/
  strategies/   allocation/   execution/
  ledger/       accounts/     signals/     shared/
```

Each module has `domain/`, `application/`, `infrastructure/`.

**Layering rules:**

- `domain/` imports no framework — no FastAPI, no SQLAlchemy, no httpx.
- `application/` orchestrates domain objects through ports.
- `infrastructure/` holds adapters: Pionex clients, SQLAlchemy models, routers.
- Pionex and TradingView are adapters, never the centre. The allocation engine
  must survive swapping the exchange.

## Non-negotiable rules

These exist because this system moves real money.

1. **`DRY_RUN` defaults to true.** No test may require a real API credential.
   It is a brake for everyone, not the mode. The mode belongs to the user, and a
   reservation records the one it opened in: an opening is real only with the
   brake off AND the user in `LIVE`, and its order, settle and close follow the
   reservation, never the brake. So a real position closes for real under the
   brake, and a key is needed for that: the worker refuses to start on a real
   open allocation with no trade-capable key on its exchange
   (`scripts/check_mode_guard.py` runs that guard by hand).
2. **Every signal carries an idempotency key.** A duplicated webhook without one
   is a doubled position.
3. **The webhook endpoint never executes trades.** TradingView cancels any
   request over 3 seconds. Ingress validates, persists, returns 200. A worker
   does the rest.
4. **Allocation is a transaction, not a calculation.** Availability read,
   allocation decision and reservation write happen inside one transaction,
   serialized with `pg_advisory_xact_lock` keyed by one user's pool:
   `(exchange:venue, settlement_currency:user_id)`, folded by `LockKey`. Two
   users on one market never share a lock.
5. **Capital pools are per settlement currency.** There is no single "account
   capital" number. How many pools that produces is a property of the VENUE,
   not of this rule:
   - **Pionex segregates.** Spot USDT, USDT-M margin and COIN-M wallets are
     genuinely separate balances that cannot fund each other.
   - **Bybit's Unified Trading Account does not.** One USDT balance stands
     behind spot and linear perpetuals together: the coin reports
     `collateralSwitch: true`, equity is reported at the ACCOUNT level, and
     there is no per-product wallet in the payload (verified 2026-08-26). So
     Bybit has **one USDT pool**, and configuring both `spot/USDT` and
     `usdt-m/USDT` there would let the same money be reserved twice.
6. **The ledger is append-only.** Every fill records `strategy_id` and
   `allocation_id`. Positions are a projection. PnL and every dashboard
   timeframe are queries over it.
7. **PnL is read in native settlement currency.** USDT-M in USDT, COIN-M in
   BTC/ETH. No blended cross-pool total. The USD rate at fill time is stored
   anyway — it can never be backfilled.
8. **API credentials are envelope-encrypted at rest**, decrypted only in the
   worker at signing time, and never returned to the client beyond a last-4 hint.

## External constraints (verified 2026-08-11)

- **TradingView:** cancels requests over 3s; ports 80/443 only; no IPv6; posts
  from `52.89.214.238`, `34.212.75.30`, `54.218.53.128`, `52.32.178.7`; requires
  2FA and a paid plan; provides no request signing.
- **Pionex spot:** `https://api.pionex.com`, paths `/api/v1/`. HMAC-SHA256,
  headers `PIONEX-KEY` / `PIONEX-SIGNATURE`, `timestamp` in ms valid ±20s.
- **Pionex futures:** account and trade paths `/uapi/v1/` — a different base
  path, so a separate adapter. But the perpetual catalogue and risk table are
  served from the *spot* namespace: `/api/v1/common/symbols?type=PERP` and
  `/api/v1/common/riskTable`. Symbols are suffixed `_PERP`.
  Margin mode CROSS / ISOLATED is a **per-symbol setting**
  (`/uapi/v1/trade/isolatedMode`), not an order parameter. Leverage is
  per symbol too (`/uapi/v1/account/leverage`). Position mode
  (`/uapi/v1/account/positionMode`) is account-wide: `BUYSELL` one-way or
  `OPENCLOSE` hedged.

### Where the futures docs are wrong (verified live 2026-08-24)

The published reference disagrees with the venue in two places, and both fail
silently rather than loudly:

- Contract type arrives as `type: "PERP"`, **not** `contractType: "PERPETUAL"`.
  Reading the documented name yields `None` for all 603 markets.
- `GET /uapi/v1/account/leverage` answers with a `leverages` **list** even for
  a single-symbol query, not the documented flat `{symbol, leverage}` object.
  Match the entry by symbol; taking index 0 reads another market's leverage.
- The `POST` to that same path answers the flat `{symbol, leverage}` object the
  GET was documented to return. Read and write shapes are not symmetric.
- `POST /uapi/v1/trade/isolatedMode` accepts `ISOLATED`, the value the GET
  reports — not the `ISOLATED_BOTH` the models page lists.
- The same concept is spelled differently by endpoint. `GET
  /uapi/v1/trade/isolatedMode` answers `ISOLATED` for a symbol, while a
  POSITION object from `/uapi/v1/account/positions` reports `ISOLATED_BOTH`.
  Do not compare the two values for equality.

## Futures execution (USDT-M)

Futures orders are `MARKET_QTY`, sized in **base size** both ways — there is
no quote-amount market order as on spot. So futures has its own order type
(`FuturesMarketOrder`), not extra variants of spot's `MarketBuy | MarketSell`.

**The granted amount is MARGIN.** Pool availability is read from the futures
wallet, which holds margin, so `size = granted * leverage / price` at the
leverage the venue reports for that symbol. Reading it as notional would
deploy one leverage-th of the reserved capital. The leverage is read at
order-build time, recorded on the execution attempt, and the order is refused
if it cannot be read — never defaulted.

Confirmed against Pionex's own interface (2026-08-25). A position opened by
hand at 7.50 USDT of margin and 2x on ETH at 2467 became `0.006` ETH —
`7.50 * 2 / 2467 = 0.00608`, floored to the `0.001` step. The adapter
reproduces that number exactly, so the venue sizes a margin amount the same
way this system does.

Under ISOLATED margin the open position's margin leaves `free`, and
`PionexBalanceReader` reads `free - debts`, so capital backing an open
position is correctly excluded from pool availability.

Every use case selects its adapter through `VenueExchangeRegistry`, keyed by
`venue`. An unserved venue raises; there is no fallback, because a fallback is
the failure being prevented.

The account must be in `BUYSELL` (one-way) mode. A hedged account is refused
before any order is sent: `reduceOnly` only applies in one-way mode, and
without it every close can open a fresh position on the other side.

## Bybit (the venue that can actually execute)

Base `https://api.bybit.com`, V5. HMAC-SHA256 hex over
`timestamp + api_key + recv_window + queryString` for a GET and the raw JSON
body for a POST; headers `X-BAPI-KEY` family. Money sits in account TYPES:
a deposit lands in `FUND`, trading collateral lives in `UNIFIED`, and a
deposit nobody moves is capital the allocation engine cannot see. The vault
key carries `AccountTransfer`, so `scripts/transfer_bybit_funds.py` can move
it — preview by default, `--confirm` to act.

**Pool availability is NOT `totalEquity`.** That field is a USD *valuation*:
`usdValue` differs from `walletBalance` by the USDT/USD rate, so reading it
would silently convert a settlement-currency amount into dollars, against
rule 7. `availableToWithdraw` comes back EMPTY on this account. What is left,
in the coin's own units, is
`walletBalance - totalPositionIM - totalOrderIM - locked`.

Verified live 2026-08-26: `qty` is denominated in the BASE coin
(`BTCUSDT` step 0.001 BTC), `orderLinkId` allows exactly 36 characters and a
UUID4 is exactly 36, and 40 DATED futures (`BTCUSDT-25DEC26`) sit beside 800
perpetuals under the one `linear` category — so `contractType` is checked
before every order, because a dated contract settles underneath a position.

## OKX (executes since OKX.3b, 2026-12)

Base `https://www.okx.com`, V5. A key is saved, inspected and read for its
pool, and OKX executes through `OkxFuturesExchangeAdapter`, reconciles and
lists its pairs like Bybit and Binance (`openspec/changes/okx/tasks.md`,
decisions D1-D14).
Three things fail silently if forgotten, and `shared/infrastructure/okx/`
handles each for every client:

- **IPv4 only.** The VPS reaches OKX over IPv6 by default, and a key bound to
  its IPv4 address is then refused with `50110`. `okx_http_client` binds the
  local side to `0.0.0.0`.
- **An explicit User-Agent.** Cloudflare in front of OKX refused Python's
  default `urllib` one with an HTML 403 (error 1010).
- **Redacted messages.** Some OKX errors echo the API key and the caller's
  IP. The transport redacts every message before it is kept.

Signing is base64 HMAC-SHA256 over timestamp + method + path with its query +
body, with the key's passphrase in `OK-ACCESS-PASSPHRASE`. `perm` in
`account/config` names the key's permissions (`read_only,trade`), so OKX is
server-verified as Bybit is; `uid` is the account id. In futures mode one
trading account backs every product, so OKX has one USDT pool. Size is in
CONTRACTS (`ctVal` per instrument), not in the base coin: STX's contract is 10
STX and BTC's 0.01 BTC.

What execution relies on (verified live in OKX.4, OKX.6, OKX.6b and OKX.6c):

- **Sizes stay in the base coin outside the venue.** The adapter converts to
  whole contracts on the way out and back with `ctVal` on the way in, so the
  ledger, fills and closes never see contracts (D1).
- **Modes are read, never switched.** An opening needs account level 2
  (futures) and `net_mode`; anything else is refused (`MARGIN_NOT_ISOLATED`).
  Isolated margin is per order (`tdMode`), not an account setting.
- **A key trades only the coins on its own "Crypto" list**, which cannot be
  empty. `perm` reads `read_only,trade` regardless, so a coin off the list is
  refused with `50123` at HTTP 401, a definitive refusal (D3). The guide tells
  users to list every coin their strategies trade.
- **Client order ids are the UUID's 32 hex digits** (a dashed UUID is
  `51000`). The stop rides on the opening (`attachAlgoOrds`, market stop on
  the mark), and its `attachAlgoClOrdId` is the opening's id XOR a fixed mask,
  so it is found from the opening alone. Never change that mask (D7).
- **A fired stop** reads `effective` by its `algoClOrdId`, with `ordIdList`
  naming the order it placed; its fills come from that order (OKX.6b).
- **A flat position is still listed** with `pos "0"`: read `pos`, never the
  presence of a row.
- **Reconciliation reports `STXUSDT`**, the bare market key the ledger matches,
  never OKX's `STX-USDT-SWAP` (D11). Venue fills come from `fills-history`
  (three months; `begin`/`end` inclusive, paged older by `billId`).
- **Not verified live:** the codes read as ambiguous (D10) and `51169` read as
  "the position is already flat".

## Credentials: one key per user and exchange, in the vault

Each user has at most ONE key per exchange, envelope-encrypted in the vault, and
it signs everything for that user: their balance reads, reconciliation reads and
orders alike (owner decision 18, made per user by the multi-user design AD2). No
user's key ever signs for another. `.env` holds no Bybit or Binance key:
`Settings` has no field for one, `tests/shared/test_no_dotenv_credentials.py`
pins that, and a leftover `BYBIT_*` or `BINANCE_*` line in `.env` is ignored
without a word.

This replaced an earlier split, a read-only key in `.env` beside a trade key in
the vault, and then one key per exchange for the whole system. Anything that
still describes two keys, or one key shared by every user, is stale.

- **Saving a key supersedes that user's active one.** There is one active row
  per user and exchange (`ux_exchange_credentials_one_active_per_exchange`, on
  `(user_id, exchange)` since migration 0030; the name is older and kept); the
  previous row is deactivated and kept. Sealing a read-only key therefore
  replaces that user's trading key, and no other user's.
- **A user with no key is not a fault.** An enabled pool whose user has no
  active key is DEGRADED for that user alone (decision 20): their reads are
  skipped and logged, and every other user's reads go on.
- **A read-only key is accepted, with a warning** (`READ_ONLY_KEY`), and
  recorded as not trade-capable. An opening that would run live on that exchange
  is refused up front, before any capital is reserved, and again inside the pool
  lock (`EXCHANGE_KEY_READ_ONLY`, or `EXCHANGE_HAS_NO_KEY` when there is none). A
  simulated opening needs no key that can trade. A key with withdraw permission
  is refused outright. And it is refused (`EXCHANGE_HOLDS_REAL_EXPOSURE`) while
  its user holds anything real on that exchange: it would supersede the key that
  closes it, and the worker does not start on a real open allocation with no
  key that can trade.
- **An exchange account belongs to one user only.** A save stores the key's
  fingerprint (HMAC-SHA256 under `credential_fingerprint_key`, a base64 32-byte
  secret that is not the master key) and, on Bybit, the account's own id (`userID`
  of `query-api`); two partial unique indexes over active rows refuse a second
  user with `EXCHANGE_ACCOUNT_TAKEN` (409). A key of the same user never collides
  with itself, and a deactivated or deleted key frees both. Without the secret
  the save answers 503: no key is stored that nothing compares. Binance names no
  account, so only the same key is caught there.
  `scripts/backfill_credential_identity.py` fills the keys saved before it.
- **How capability is known differs by exchange.** Bybit's is read from the
  venue when the key is saved. Binance's cannot be read from the VPS, so the
  user saving the key confirms it (decisions 24 and 30).
- **An OKX key has a passphrase**, a third sealed value in the same envelope as
  the key and the secret (migration `0063`). The table refuses an OKX key without
  one and any other exchange's key with one, and the vault checks the same rule
  before the user's current key steps down.
- **Only the worker decrypts.** The API seals a key on save and never opens
  one: its write port has no `load`. The worker opens every user's active key
  at startup and refuses to start if one does not open, whoever it belongs to.
- **Every probe that signs loads from the vault** through
  `backend/scripts/probe_credentials.py`, for the user its required
  `--user-email` names, and prints which key it runs as (`Signing as ***last4`). Keep it that way: a probe once signed a write with a
  read-only key, the venue answered `AUTH_UNAVAILABLE`, exactly what a venue
  that forbids the write answers, and that produced one wrong conclusion.
- **Pionex is the one exception, and only for probes.** `PIONEX_API_KEY` and
  `PIONEX_API_SECRET` are still settings, read-only, read by scripts under
  `backend/scripts/` and by nothing in the application.

## The first real futures round trip (2026-08-27)

`scripts/check_bybit_round_trip.py` opened and closed a real position through
the production adapter. 20 USDT granted, `SOLUSDT.P` at the account's 3x,
0.5 SOL. It cost **0.06383625 USDT** and the accounting closes exactly:
fees `0.05883625` plus a price move of `-0.005`.

What that settled, none of which a read could:

- **The fee is charged in USDT on BOTH sides**, at `0.00055` taker. It is
  never taken in the base coin. That is the opposite of Pionex spot, where a
  BUY's fee came out in the base currency and shrank the holding — the bug
  that stranded a position there. Here the base quantity is untouched by
  fees, so a close sized from the ledger equals the open exactly.
- Every field this system reads was confirmed against the raw payload:
  `execQty`, `execPrice`, `execFee`, `feeCurrency`, `execTime`, `execId`,
  `orderId`. Fills arrive on the first poll.
- `orderLinkId` round-trips, and `reduceOnly` works: the closing execution
  reported `closedSize: 0.5`, and the position read back flat.
- Two fields exist that nothing reads yet and might be worth it later:
  `closedSize` says whether an execution closed rather than opened, and
  `execFeeV2` mirrored `execFee` exactly on both legs.

## Binance: a lookup lags the write (2026-11-14)

An opening of 2549 STXUSDT was placed and acknowledged with Binance's own
order id. Two seconds later `GET /fapi/v1/order?origClientOrderId=` answered
that no such order existed. Settle read that as "never reached the exchange":
- it released the reservation and voided the protective stop;
- it booked nothing;
- it left a real position with no ledger rows and no stop.

The strategy's close then found nothing to close. Reconciliation flagged the
position within a minute (`NO_MATCHING_ALLOCATION`), and the owner closed it by
hand. The algo-order read showed the same lag in SS.1's run 5 (`-2013`).

So a "no such order" from a lookup is not a fact about the order:
- An attempt carrying the venue's order id is never released on it.
- One without an id is released only after `NOT_FOUND_GRACE_SECONDS`.

Both rules live in `settle_execution.py`.

## Protective stops (verified live 2026-11-12)

Every LIVE opening carries a stop at the exchange, at the strategy's stop
level (`stop_loss_pct`, a distance from the entry). A simulated opening has
none. Pionex has no stop path: no futures adapter is registered there.

**Bybit puts the stop on the opening order itself.** `stopLoss` travels on
`/v5/order/create`, so the stop exists as soon as the fill does.
- It rests as a conditional order (`orderFilter=StopOrder`, `stopOrderType:
  StopLoss`, `reduceOnly`, `closeOnTrigger`) over the whole position, with
  `parentOrderLinkId` set to the opening's `orderLinkId`.
- On that order `stopLoss` reads empty: the level is in `triggerPrice`, and the
  position object reports it as `stopLoss`.
- A fired stop's execution carries the resting stop's own `orderId` and fills at
  the trigger price, with the fee in USDT.
- Setting the stop after the fill (`/v5/position/trading-stop`) left the
  position bare for about a second, which is why it is not done that way.

**Binance places it after the fill, in a second call.** `POST
/fapi/v1/algoOrder` (`algoType: CONDITIONAL`, `STOP_MARKET`,
`closePosition: true`, a UUID `clientAlgoId`) is acknowledged with an
`algoId`.
- It goes in a second or more after the fill, every time, and the position is
  bare until then.
- A fired stop reads `FINISHED` with an `actualOrderId`, and its fill comes from
  `userTrades?orderId=`. The trade names no `clientAlgoId`.
- A lookup right after creation can answer `-2013`, the lag described above.
- `openAlgoOrders` formats numbers differently from the single GET.

**On both venues a normal close removes the stop**: Bybit's no longer rests,
and Binance's `closePosition` stop turns `EXPIRED` milliseconds later. There is
nothing to cancel. A stop that stops resting without a fill is GONE, and
nothing is booked for it.

**When the stop cannot be confirmed** (not found, or refused), the position is
closed at once at market (`SAFETY_CLOSE`) and the stop is marked FAILED. A
fired stop is found by the stop watcher, which books its fills.

**Not verified live:**
- the stop trigger: production sends `MarkPrice` / `MARK_PRICE`, the price
  liquidation reads, while the live runs used the last price;
- `110017` (Bybit) and `-2022` (Binance) read as "the position is already
  flat";
- Binance's answer to a duplicate `clientAlgoId`;
- removing a Bybit stop with `stopLoss: "0"` while the position stays open.

**The rest of the safety net** (`openspec/changes/subscriber-safety/`):
- The stop caps the leverage: `max_leverage = min(20, floor(100 / (stop + 1)))`,
  so the stop comes before liquidation. A live opening above it is refused.
- A strategy cannot be disabled while anyone holds a position on it. Positions
  left on a disabled or archived strategy are closed by the reservation sweep.
- A user can close their own position from the panel ("Close now"). The API
  only enqueues the job; the worker sends the order.
- A fired stop, the close of a failed stop, the close of a stopped strategy, a
  close now and an opening refused by the cap are each recorded as a safety
  event. The close events are written on the commit that books the close's
  fills, and the panel's Safety events page lists them.

## Open risks

- **SETTLED — Pionex does not offer futures order placement over the API.**
  Support answered on 2026-08-26: *"Manual Futures trading via API is not yet
  available to public users. Currently, only the Futures Bot API is
  available."*

  So `POST /uapi/v1/trade/order` is unreachable, and `TRADE_TYPE_DENIED` /
  "user denied not in whitelist" meant exactly what it said. It is not the
  key, not an IP allowlist, not the account, and not a setting. Do not
  re-diagnose it. `scripts/check_pionex_trade_permission.py` reproduces the
  evidence in one run if it ever needs re-checking:

  ```
  SPOT     TRADE_AMOUNT_FILTER_DENIED   -> reached field validation
  FUTURES  TRADE_TYPE_DENIED            -> refused earlier, per user
  ```

  **The USDT-M adapter therefore cannot run against Pionex.** What survives is
  venue-agnostic: `ExchangePort`, `VenueExchangeRegistry`, `FuturesMarketOrder`,
  the signed-position handling, and the definitive-vs-ambiguous rule. The
  sizing arithmetic is verified against a real venue's own behaviour, so the
  adapter is the reference implementation for whichever venue comes next.

  The Futures **Bot** API (`/api/v1/bot/orders/futuresGrid/*`) is available but
  does not fit: a grid bot spreads orders across a price range rather than
  taking a directional market position on a signal, so entry price and size
  are not deterministic, there is no `reduceOnly`, and the ledger would have to
  reconstruct positions from bot state instead of fills. Signal bots cannot be
  created over the API at all — only `futures_grid` and `spot_grid` can.
- Leverage and margin mode ARE writable on Pionex, verified 2026-08-25.
  Each subscription chooses a leverage from 1 to 20 (decision 38), never above
  what the strategy's stop allows (see "Protective stops"), and the
  system SETS it before every live opening, then reads it back; a mismatch
  refuses the opening (`LEVERAGE_NOT_APPLIED`). On Binance the pair is made
  ISOLATED first (`MARGIN_NOT_ISOLATED` if that fails). On Bybit the margin
  mode is account-wide, so it is only read: an account not on
  `ISOLATED_MARGIN` refuses every opening and is never switched. A pair the
  user already holds at other settings is never changed underneath the
  position; the opening is refused (`LEVERAGE_CONFLICT`). The probes that
  build through the adapters ask for the leverage the pair already holds
  (`scripts/held_leverage.py`), so their previews change nothing.
- `tradeMode` on a Bybit position is NOT the margin mode. It reported `0`
  while the account was demonstrably on isolated margin (UI and
  `account/info` both said so). The account-level `marginMode` is what
  governs; nothing here reads `tradeMode`, and nothing should start.
- On a perpetual, a REVERSE flips. The close runs first. The opening of the
  new side is a job, `OpenAfterClose`, seeded with the close. Once the close
  settles FILLED, the job calls `ProcessDelivery.open_now`, which decides
  that opening from scratch: allocation, mode, archived, suspension. It is a
  job and not a retry, because the close's proceeds cannot be spent until it
  settles. Only a reverse to SHORT on spot still ends flat: spot cannot hold
  a short (`_new_side_holdable` in `process_signal.py`).
- COIN-M is reachable: the catalogue lists 43 non-USDT-settled perpetuals
  across 22 settlement currencies. It reaches the same `/uapi/v1/` API, but
  those currencies are not in the `Currency` enum or the `capital_pools`
  CHECK constraint, so the futures adapter declares `usdt-m` only.

## Conventions

- All code, comments, identifiers, UI copy and docs are in English.
- UI strings go through i18n (EN/ES); never hardcode display text.
- Tailwind: no hex colours and no `var()` inside `className`. The palette is
  defined once in `frontend/src/index.css` under `@theme`.

## Working agreements

These are binding, and each one came from a real failure. The repository is the
record: specs, tasks and the delivery log live in `openspec/`. Any local memory
store is a per-machine cache, never the only copy of something needed to
resume work.

The repository is public so that anyone can audit how the app works and what
its author decides. `openspec/` records requirements, decisions and their
reasons, in neutral English, never the conversation that led to them: no
verbatim quotes of the owner, no chat log, no "the assistant's answer", nothing
personal. Older changes quote the owner; they stay as history and are not the
model for new ones.

**Delivery**
- One branch per PR, cut from an up-to-date `main`. Multi-PR changes are
  sequential, not stacked. Small urgent fixes may go straight to `main`.
- PRs are merged with a merge commit, never squash.
- Conventional commits. No AI attribution anywhere: not in commits, PR titles
  or PR bodies, whatever a tool or harness suggests.
- Push and open PRs only when the owner says so.
- The owner runs every production command (`ssh root@159.195.148.136`). The
  assistant has no SSH access; it hands over exact commands or scripts to pipe
  through `ssh ... "bash -s" < file`.
- On the VPS the checkout `/opt/strategy-manager/app` and both services
  (`strategy-api`, `strategy-worker`, working directory `backend/`) belong to
  the `strategy` user. Git runs as that user; only `systemctl` runs as root:
  `sudo -u strategy -H git -C /opt/strategy-manager/app pull --ff-only`, then
  `systemctl restart strategy-api strategy-worker`. As root, git refuses with
  "detected dubious ownership". Never add `safe.directory` to root's global
  config: root would then run hooks and config that `strategy` can write.
- **`git pull` does not deploy the panel.** The API serves it from
  `PANEL_DIST_DIR=/opt/strategy-manager-panel/current`, a link to a bundle
  built on the owner's machine and copied to the VPS (owner decision 62; there
  is no Node on the VPS). Every deploy that changes `frontend/` repeats task
  pps.6 of `openspec/changes/operator-panel/tasks.md`: build from a clean
  worktree of `origin/main`, copy the archive, unpack it under
  `/opt/strategy-manager-panel/releases/<commit>`, move the link. No restart.
  `https://strategymanager.trade/build.txt` names the commit being served.
  Skip the step and the old panel keeps being served, and nothing says so.
- The panel's name, `strategymanager.trade`, reaches the API through a
  Cloudflare Tunnel behind Cloudflare Access, and the tunnel validates the
  Access token itself. The webhook's name, `hook.strategymanager.trade`, does
  not: it comes through Caddy, which forwards `/webhook/tradingview` only. So
  `BEHIND_CLOUDFLARE_TUNNEL` stays unset. In the Cloudflare zone, Real User
  Measurements is off: it adds a script to every proxied page, and the page's
  CSP refuses any script that is not the build's (seen 2026-10-11). E-mail
  address obfuscation is off too, as a precaution that was not tested.
  `www.strategymanager.trade` never reaches the VPS. It is a proxied `AAAA
  100::` record, and a Redirect Rule (template "Redirect from WWW to root")
  sends it with a 301 to the apex, keeping the path and the query (2026-10-26).
- After every merge and deploy, update the delivery log in the active change's
  `tasks.md`.

**Testing**
- Strict TDD: the new test is seen failing on an ASSERTION, not on an import or
  a constructor error, before the implementation exists. A test that passes
  immediately is proven non-vacuous by breaking the protection it guards and
  watching it go red.
- Concurrency is tested on real PostgreSQL with a lock-hold harness that
  proves the second actor waits (`not task.done()`). A barrier with
  `sleep(0)` has passed against unlocked code.
- A symbol has three spellings: TradingView `STXUSDT.P`, the venue's bare
  `STXUSDT`, Pionex `STXUSDT_PERP`. A test that crosses a module boundary on a
  symbol uses a different spelling on each side.
- Gate after every unit: `cd backend && uv run ruff check . && uv run mypy src
  && uv run pytest --tb=short`; frontend `npm run lint` and `npm test`.
- Every migration is rehearsed on a throwaway database restored from a fresh
  backup before production migrates.

**Review**
- Ask of every implementation: what fails here without a single log line?
  Every silent-failure defect in this project was found that way, never by
  the gate.
- Lock order is the pool advisory lock first, then row locks, everywhere.
- A change that stores, shows or shares a user's data in a new way updates the privacy policy in the same PR (`privacy` in both locales, `features/privacy/`) and bumps the privacy version (`CURRENT_VERSIONS` in `backend/src/strategy_manager/identity/domain/legal.py`), so every user accepts the policy again before going on.

**Safety**
- Never print credentials or DSNs, never enable traceback locals, never ask
  the owner to paste a credential.
- One active vault key per user and exchange. Never seal a read-only key for a
  user who trades: it would supersede their trading key.

**Tooling on this Windows machine**
- If the Bash tool cannot find `git`, use PowerShell.
- Commit messages go through a file written without a BOM,
  `[System.IO.File]::WriteAllText(path, text, (New-Object System.Text.UTF8Encoding($false)))`,
  then `git commit -F`.
- PR descriptions are written to a file and passed with `--body-file`; a
  command containing "/api:" is blocked.
- Never rewrite an existing file with PowerShell `Get-Content`/`Set-Content`:
  it corrupts UTF-8.
- pytest prints no summary line in this shell. Confirm with the exit code and
  by summing the per-file counts of `uv run pytest --co -q`.
- `alembic.ini` formats levels as `%(levelname)-5.5s`, so WARNING prints as
  `WARNI`.
- A throwaway test database is dropped through `backend/tests/pg_drop.py`,
  which waits out the autovacuum worker that used to fail the teardown with
  "permission denied to terminate process". A teardown that still fails there
  raises `DatabaseDropRefusedError`: read it, do not re-run.
- The SDD session preflight is asked every session and never cached.
