# Tasks: BingX

BingX USDT-margined perpetuals as a fourth venue beside Binance, Bybit and OKX. Task MV.1 of
`openspec/changes/more-venues/`, whose specs S1-S3 apply here unchanged. Branch per PR from an
up-to-date `main`. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

- **S1** A user trades a strategy on BingX as on Binance, Bybit and OKX today (more-venues S1).
- **S2** Every rule that holds on the other venues holds on BingX (more-venues S2).
- **S3** The privacy policy and the terms name BingX, with the versions bumped (more-venues S3).

## Tasks

- [x] BX.1 Read-only probe (`backend/scripts/check_bingx_read.py`), 2026-12-15. The vault cannot
  hold a BingX key yet, so the probe asks for the key at the terminal, stores nothing, sends only
  GETs over IPv4, and prints no secret, account id, IP address, or order or trade id. Its pure
  parts (the signature, the redaction, the permission names) are tested in
  `tests/scripts/test_check_bingx_read.py`. Run from the VPS; findings below.

- [x] BX.2 Domain and storage. Branch `feat/bingx-domain`. Migration `0064`:
  - The seven `ck_<table>_exchange` CHECKs accept `bingx` and keep the four exchanges they named.
    No row changes. BingX signs with a key and a secret only, so `exchange_credentials` gains no
    column, and its `exchange` column carries no such CHECK.
  - The downgrade refuses while a BingX key is stored, active or not; with none, a row still
    naming `bingx` makes the CHECK recreation fail and the transaction rolls back.
  - `Exchange.BINGX` joins the enum. Nothing serves it yet: no key policy and no inspector, so a
    key sent for it is answered 404 like any unserved exchange.
  - Rehearsal on a copy restored from a fresh backup, then the production migration, both
    owner-run: done 2026-12-15 (delivery log).

- [x] BX.3 The read side: a key is saved, inspected and read for its pool. Branch
  `feat/bingx-read`.
  - `shared/infrastructure/bingx/`: signer (every param plus an ms `timestamp`, sorted, joined
    raw, lowercase hex HMAC-SHA256 appended as `signature`; the key in `X-BX-APIKEY`), transport
    (the `{code, msg, data}` envelope read by its code whatever the status; `get_bare` for the one
    read documented without it), GET-only read client, factory. Every client binds the local side
    to `0.0.0.0` (IPv4 only) and sends `strategy-manager/1.0` as its User-Agent. Every venue
    message is redacted (long tokens, IPv4, IPv6, runs of 7 or more digits); a transport failure
    keeps only the exception's class.
  - Key inspector: the perpetual balance read (rule 8a), then `apiPermissions`, then `uid`, which
    is the account id. `100001`, `100004`, `100413` and `100419` (the source IP outside the key's
    list) are `KeyRejected`, the rest `VenueUnreachable`.
  - Permission policy, the same as Bybit's: codes 1 (spot trade) and 2 (read) are dropped; 3
    (perpetual trade) makes the key trade-capable, and without it the key is read-only; 4
    (universal transfer) and 7 (sub-account transfer) move money only between the owner's own
    accounts and are accepted as `AccountTransfer` and `SubMemberTransfer`; 5 (withdraw) is
    refused, and so is any code not known here. A missing or unusable list is
    `PERMISSIONS_UNAVAILABLE`.
  - `KEY_POLICIES` serves BingX as `SERVER_VERIFIED`, and the vault refuses a BingX key recorded
    as owner-confirmed. `KNOWN_FUTURES_POOLS` gives BingX one `usdt-m/USDT` pool: the perpetual
    wallet, which BingX keeps apart from spot. The balance reader refuses a pool on any other
    venue, and reads `balance` as total and `availableMargin` as available; `equity` is not read.
  - The worker reads a BingX pool's balance in the balance sync and the per-job refresh.
  - The panel's served list names BingX, and the privacy policy and the terms name it.
  - No strategy can be created on BingX yet: the pair catalogue does not serve it, and no
    execution adapter is registered.
  - Deployed 2026-12-15 (delivery log).

- [x] BX.4 Move USDT into the perpetual wallet with the user's vault key. Branch
  `feat/bingx-transfer`. `backend/scripts/transfer_bingx_funds.py`, after Bybit's
  `transfer_bybit_funds.py`:
  - It signs with the vault key of the user `--user-email` names, prints which key, and previews
    by default: the USDT free in the funding and spot accounts and the perpetual wallet's balance.
    Only `--confirm` moves money, from `--from` (`fund` by default, or `spot`) to `USDTMPerp`, at
    most 1,000 USDT, and never more than the source holds.
  - `POST /openApi/api/asset/v1/transfer` (`fromAccount`, `toAccount`, `asset`, `amount`), signed
    like a GET with the parameters in the query. BingX takes no client id for it, so a retry
    could move the money twice: the script never retries, and a failure whose outcome is unknown
    says to read the balances before running it again. Only an authentication refusal
    (`100001`, `100004`, `100413`, `100419`) counts as nothing moved; a timeout, an answer that
    is not BingX's, any other code (BingX lists "system busy" and internal errors), and balances
    that cannot be read afterwards are all unknown outcomes.
  - BingX can answer `code` 0 with a non-empty `transferErrorMsg`; that is a failure, not a
    transfer. The balances are read again after a transfer, and the account's answer is the
    outcome, not the acknowledgement.
  - Nothing printed carries a key, an IP, an account id or the transfer's id.
  - Owner-run on the VPS once the user's BingX key is in the vault with the universal-transfer
    permission (code 4).
  - Sources: BingX's own API reference (`BingX-API/api-ai-skills` on GitHub, fund and spot
    account) and ccxt's `bingx.py`; BingX's docs site renders only in a browser.
  - Run live 2026-12-16 (delivery log).

- [x] BX.5 Write probe with funds (`backend/scripts/check_bingx_write.py`). Branch
  `feat/bingx-write-probe`. It answers what BX.1 left open before the execution adapter is
  specified, on `SOL-USDT` by default:
  - **Signing values that carry JSON.** BingX signs the raw string, but when it contains `[` or
    `{` the values (never the keys) travel URL-encoded in the request URL, as
    `encodeURIComponent` does (BingX's authentication reference). `BingxSigner` does that, so the
    stop attached to an opening (`stopLoss`, a JSON string) can be sent; a string with neither
    character goes on the wire exactly as before.
  - `BingxTransport.delete`, signed the same way, to cancel an order.
  - It signs with the vault key of the user `--user-email` names and prints which key. It
    previews by default with GETs only: whether the VPS has an IPv6 route to BingX (no address
    printed), the symbol's catalogue row (`status`, `apiStateOpen`, steps and minimums), the mark
    price, the position mode, the margin type and leverage, any position or open order on the
    symbol, and the perpetual wallet's USDT row (`balance`, `equity`, `availableMargin`).
  - `--confirm` writes only when the account is one-way (`dualSidePosition` false), holds no
    position and no open order on the symbol, the symbol accepts openings over the API, and the
    margin the opening needs is within the available margin. The system never switches the
    position mode; the user does it in BingX's interface.
  - With `--confirm`: the margin type is made `ISOLATED` and the leverage (`side` `BOTH`,
    `--leverage`, 2 by default) set and read back. A one-way SHORT opens at market at the smallest
    size meeting both minimums (`tradeMinQuantity`, `tradeMinUSDT`), with a client order id that
    is a dashed UUID and a `STOP_MARKET` stop on the mark price `--distance` above the mark (30%
    by default) attached as `stopLoss`. Then it reads: the opening by its client order id, the
    position (side and sign of a one-way short), the resting stop in `openOrders`, and the wallet
    row again (whether `equity` moves with the unrealized PnL in USDT or is a USD valuation).
  - **A duplicate client order id**: the close is first sent as a reduce-only BUY reusing the
    opening's client order id. A refusal is recorded with its code and the close is then sent
    with a fresh id; an acceptance is recorded as "BingX does not refuse a reused id", and that
    order is the close. Either way only a reduce-only order carries the reused id, so it cannot
    open anything.
  - After the close it reads the order, the position (how a flat position reads), whether the
    stop still rests (cancelled with `DELETE` if it does), and the fills of both orders
    (`allFillOrders`, `tradingUnit` `COIN`): side, quantity, price, fee and its sign, realized
    PnL, and every field name a fill carries. Finally the leverage and the margin type are put
    back as found.
  - If anything fails after the opening was sent, it sends a reduce-only close and reads the
    position; a position it cannot confirm flat, or a stop it cannot cancel, ends the run with
    the words CLOSE BY HAND or CANCEL BY HAND. It never retries an opening. An empty position
    read counts as flat only after the close read flat, or when the opening's own record says
    it never filled: a read can lag the write, so otherwise the opening is looked up by its
    client order id and the position read again, and if it still cannot be seen the stop is
    left resting, nothing is put back, and the run says CLOSE BY HAND.
  - Nothing printed carries a key, an IP, an account id, an order or position id or a client
    order id: ids are printed as their length, and venue messages are redacted.
  - A fired stop is not exercised here (it needs the price to move); the round trip covers it.
  - Fills are printed field by field as BingX names them, never parsed (the first live run
    stopped on a `fee` that was not a number). `--fills` sends one GET, the symbol's fills over
    the last `--minutes` (120 by default, at most 7 days), writes nothing, and refuses
    `--confirm`.
  - Owner-run on the VPS, after switching the account to one-way mode.
  - Run live 2026-12-16 (findings and delivery log below).

- [ ] BX.6 Execution through `VenueExchangeRegistry`, after OKX.3b: modes read before each
  opening, the margin type made isolated and the leverage set and read back, sizing in the base
  coin, the opening with its stop attached, fills, stop watcher, reconciliation, pair catalogue.
  Built as units, one PR each from `main`, in this order. Nothing trades on BingX until the last
  one registers the adapter, so each earlier PR merges without changing behaviour.
  - [x] BX.6.1 Trade client and contract rules (`shared/infrastructure/bingx/`): the contract
    row (`quantityPrecision`, `pricePrecision`, `tradeMinQuantity`, `tradeMinUSDT`, `status`,
    `apiStateOpen`), mark price, positions, position mode, margin type read and set, leverage
    read and set, the opening with its stop attached, the reduce-only close, the order lookup
    by client order id and by order id, open orders, and fills by order id. "No such order"
    (`109421`) is kept apart from every other refusal.
    - Built as `instrument.py` (`BingxContract` and its rules), `trade_client.py`
      (`BingxTradeClient`, the stable fill id) and `refusals.py` (the D8 code sets), with
      `BingxTransport.get_public` for the unsigned market reads.
    - `109421` reads as "no such order" only at HTTP 200; under a 5xx it still raises.
    - An answer that wraps its rows under a name other than the expected one is an error,
      never "no rows": read as empty, it would make every stop look missing and every fill
      absent.
    - The response wrappers (`order`, `orders`, `fill_orders`, a bare list for positions) follow
      what BX.5 read live through a looser parser; BX.7 reads them through this client.
  - [x] BX.6.2 Execution adapter (`BingxFuturesExchangeAdapter`, Bybit's shape: the stop rides
    on the opening), with `find_resting_stop` and `read_stop`: symbol spelling, the mode checks,
    isolated margin and leverage, sizing, placement, fills by client order id, and which
    refusals are definitive.
    - An existing order with no fills reads as no fills yet, as on OKX; settle keeps waiting.
    - Fills are read over the last 7 days less an hour, since the order read carries no time.
    - When the opening cannot be read yet, `find_resting_stop` raises an ambiguous error, so
      the confirmation retries instead of closing a protected position.
    - A close checks no minimum and no symbol status: only a size that floors to zero is
      refused, so a position can always be closed.
    - `read_stop` believes "no such order" only if `openOrders` does not list the stop either:
      nothing live shows that the order lookup serves a stop that has not fired.
    - Independent verification found no blocker. Open for BX.7: a stop that fires between the
      opening and its confirmation is not in `openOrders`, so it reads as not found and the
      position is safety-closed although already flat, with the stop's fills left to
      reconciliation.
  - [x] BX.6.3 Reconciliation readers (positions and fills), reporting the bare spelling.
    Built, not registered (`BingxVenuePositionReader`, `BingxVenueFillReader`).
    - Positions are read for the whole account in one call, signed by `positionSide`, and
      reported as `SOLUSDT`. A cross-margin position is still reported, with a warning; a
      symbol that is not `BASE-QUOTE` fails the read.
    - Fills come from `allFillOrders` by symbol, with no order id, so a fill of an order this
      system never placed is reported too. Each is booked under the adapter's own fill id
      (D5), so a fill settle already booked is not booked twice.
    - `allFillOrders` takes no page, and whether it caps the rows is not verified. An answer
      of 100 rows or more is refused as possibly cut short (`FILL_WINDOW_ROW_CAP`), never read
      as complete. A reconciliation window covers minutes of one market. The cap itself is
      open for BX.7.
  - [x] BX.6.4 Pair catalogue and mark prices: the current mark for live use and a past
    minute's for reconciled closes. Built, not registered.
    - `BingxPublicTransport` reads market data with no key. The catalogue
      (`BingxPublicCatalogue`, `BingxPairSource`) filters every contract through
      `BingxContract.assert_can_open`, so it offers exactly what the adapter would open (D10),
      as `SOLUSDT`. A non-empty listing with no served pair raises instead of reading as empty.
    - `market_data.parse_mark_price` is shared by the trade client and the public mark source
      (`BingxPublicMarkPrices`), so an opening and a simulated fill refuse the same answers. A
      mark row that names another symbol is now refused, as on Bybit and OKX.
    - A reconciled close reads the 1-minute mark-price candle
      (`/openApi/swap/v1/market/markPriceKlines`, `interval` `1m`, the minute's first to last
      millisecond) and takes the close of the candle whose `openTime` is that minute. The shape
      is ccxt's example and is not verified live; BX.7 reads it.
    - `PublicReconciledClosePrices` serves BingX only when given a BingX host, and
      `from_settings` gives none yet; `public_mark_prices` and `VenuePairCatalog.for_settings`
      do not list BingX either. BX.6.5 registers all three.
  - [x] BX.6.5 Registration and wiring in `main.py`: BingX becomes tradeable. It registers the
    adapter (built per user from that user's vault key, on the job's exit stack), BingX in the
    reconciled exchanges, both readers, the simulated exchange with its fee rate, and the pair
    catalogue source. It waited for BX.7.
    - `BingxFuturesExchangeAdapter` joins the adapters checked against the brake at startup.
      `live_adapters_for` builds it from the user's own vault key through the trade client.
    - BingX is a reconciled exchange: a position reader (the lazy one per job, and the one
      the reconciliation cycle opens) and a fill reader, both on the trade client and signed
      with that user's key. A user without a key gets the degraded fill reader, as on the
      other venues.
    - BingX gets a simulated exchange whatever the pools, charging 0.0005, the rate seen on
      both legs of BX.5 and BX.7. It prints at BingX's own mark (`public_mark_prices`),
      which also prices open positions in the panel.
    - `PublicReconciledClosePrices.from_settings` and `VenuePairCatalog.for_settings` serve
      BingX on `bingx_base_url`. Every all-venue timeout now waits for BingX's as well.
    - With the pair catalogue serving BingX and an adapter registered, a strategy can be
      created on BingX once deployed: the panel already names BingX, draws its mark and lists
      it as served (BX.3). Its pool still comes only from a saved key (decision 21).

  Decisions for BX.6 (from BX.1 and BX.5 unless marked otherwise):
  - **D1 Sizes are in the base coin at BingX too**, so no contract conversion: the quantity is
    floored to `10^-quantityPrecision` and must meet `tradeMinQuantity` and, at the mark price,
    `tradeMinUSDT`; otherwise the opening is refused before anything is sent. `size` in the
    catalogue is not the step and is never read.
  - **D2 Client order ids are the attempt's dashed UUID**, sent as it is. BingX lower-cases a
    client id, and a UUID4's text is already lower case, so it round-trips unchanged.
  - **D3 The stop rides on the opening** as `stopLoss` (`STOP_MARKET`, `stopPrice`, `workingType`
    `MARK_PRICE`), so the adapter is `NoAfterFillStop`. `stopPrice` is formatted as a decimal at
    `pricePrecision`, never through a float (BX.5's verifier advisory). A normal close leaves
    nothing to cancel.
  - **D4 The resting stop carries no client order id**, so it cannot be found from the opening's
    id as on Bybit and OKX. `find_resting_stop` reads `openOrders` for the symbol and takes the
    one `STOP_MARKET` order on the side opposite the opening. None is "not found"; more than one
    is an `ExchangeError` naming the count, never a guess. The account is in one-way mode, so
    one position per symbol has one stop. Its order id is stored as `venue_stop_id` at
    confirmation (no schema change), and `read_stop` reads that order by id from then on.
  - **D5 A fill has no venue fill id**, and `exchange_fill_id` must be stable, because the
    ledger and reconciliation both key on it. It is built from what BingX returns:
    `<orderId>:<filledTm in ms>:<volume>:<price>`, the same in the adapter and the fill reader.
    Fills are found by order id (`allFillOrders`, `tradingUnit` `COIN`, a window of at most 7
    days around the order's time), since a fill's `clientOrderId` is empty; `fetch_fills` first
    reads the order by its client order id. The fee is `-commission`, in `currency` (USDT); the
    time is `filledTm`; the quantity is `volume`.
  - **D6 A position's side is `positionSide`** (`LONG` or `SHORT`), and its amount is always
    positive: the signed position is built from both. It is open when `positionAmt` is not
    zero; a flat position is not listed.
  - **D7 Modes**: the account must be one-way (`dualSidePosition` `"false"`) and is never
    switched; anything else refuses with `MarginNotIsolated` and a message saying where to
    change it. The symbol is made `ISOLATED` before an opening, as on Binance, and the leverage
    set with `side` `BOTH` and read back (`LeverageNotApplied` on a mismatch). A held position
    at other settings is never changed underneath (`LeverageConflict`). Not verified live: both
    writes (SOL-USDT was already isolated at 2x in BX.5).
  - **D8 Definitive or ambiguous.** Ambiguous, so the reservation is kept and the job retries:
    no answer, a timeout, a 5xx, a 408, a 429, and the busy or internal-error codes (`100500`,
    `109500`, and any code BingX lists as busy). Definitive: the authentication codes
    (`100001`, `100004`, `100413`, `100419`), a reused client id with other parameters
    (`101400`, BX.5), and every other business code. A symbol in status 25 or with
    `apiStateOpen` false is refused before sending. `109421` on a lookup is `OrderNotFound`, and
    settle's lag rule applies (an attempt with an order id is never released on it). Not
    verified live: the busy codes, and the answer to a reduce-only close of a flat position;
    until it is seen, no code is read as "already flat".
  - **D9 Spellings**: TradingView `SOLUSDT.P`, the ledger's bare `SOLUSDT`, BingX's
    `SOL-USDT`. The adapter and readers convert at the boundary, and the readers report the
    bare spelling (as OKX's D11).
  - **D10 The pair catalogue** lists `currency` USDT contracts with `status` 1 and
    `apiStateOpen` true. USDC-settled contracts are not served.
  - **D11 The simulated fee rate is 0.0005 taker** (BX.1, and charged at 0.0005 on both legs in
    BX.5). It enters the fee table in BX.6.5 with its simulated exchange, as OKX's D14.
  - **D12 Every connection leaves over IPv4** with the explicit User-Agent, through
    `bingx_http_client`: the VPS has an IPv6 route to BingX (BX.5) and keys are bound to IPv4
    addresses.

- [x] BX.7 Stop and history probe from the VPS, before BX.6.5, after OKX.6b and OKX.6c: one
  small position whose stop sits close enough to the mark to fire, then how the fired stop
  reads by its order id (status, executed quantity, its fills, whether the position reads flat),
  and GET-only: a past minute's mark price, the fills window's edges, whether `allFillOrders`
  by symbol caps its rows, and whether one order can produce several fills. Its findings settle
  D4, D5 and D8 before BingX trades.
  - The two probes are built; the owner runs them on the VPS, and their findings are recorded
    here.
  - `scripts/check_bingx_stop.py` previews by default; `--confirm` opens the smallest long with
    its stop 0.15% under the mark and waits up to 15 minutes for it to fire. It changes no
    setting: the account must already be one-way and the symbol ISOLATED. When the fired stop's
    fills do not come back by its own order id, it lists the symbol's fills since the opening,
    each named by whose order it is. A stop that does not fire ends with exit 2, closed at
    market. A failure or an interrupt closes the position.
  - `scripts/check_bingx_history.py` is GET-only. It prints PASS, FAIL or UNSETTLED for the
    catalogue, the mark, the one-minute candle, the window's begin and end filters and unique
    fill ids. It also prints the raw candle's field names, each edge as inclusive or exclusive,
    the most fills one order produced, the row count against the unverified cap, and what BingX
    answers for a window past seven days.
  - The stop probe's live run found the fired stop's fill booked under another order id than
    the stop's own, while the stop's row carries a `triggerOrderId`. The adapter's `read_stop`
    reads a fired stop's fills by the stop's own id, so it would find none. GET-only
    `scripts/check_bingx_stop_fills.py` checks, for every stop that fired in a window, whether
    its `triggerOrderId` holds fills for exactly the quantity it executed. `read_stop` is fixed
    on that evidence before BX.6.5.
  - The check's first live run showed a fired stop as two `STOP_MARKET` orders, both
    `FILLED`. `allOrders` lists the executed one, which holds the fill. Its `triggerOrderId`
    names the resting one, which holds none. The check now passes when the two orders name
    each other and exactly one holds the whole executed quantity.
  - `read_stop` was then changed to read the fills of the order the fired stop's own
    `triggerOrderId` names. That inference was wrong. The check's second live run showed
    that the resting stop's `triggerOrderId` names ANOTHER order, not the one it created.
    Following it would have booked that order's fills as the stop's: a wrong fill, which the
    stop watcher refuses as not fitting the ledger. Nothing was affected, since BingX is not
    registered.
  - Corrected: the link is one-way. The order a stop created names the resting stop as its
    `triggerOrderId`, and `allOrders` lists it. `read_stop` now reads `allOrders` over the
    fills' window (`BingxTradeClient.orders_in_window`; its 1000-row limit refuses as
    possibly cut short) and takes the one order naming the stop. It books that order's fills
    and returns it as `exchange_order_id`. Not listed yet, the stop's own fills are read,
    which read as not published yet. Two orders naming the stop are an `ExchangeError`. The
    stop's own `triggerOrderId` is never followed. The check verifies exactly this from the
    resting stop and records what the stop's own `triggerOrderId` names. It runs on the VPS
    again before BX.6.5.
  - Run live 2026-12-18, the corrected check passing (findings and delivery log below).

Later tasks, in the more-venues order: the panel (BingX among the exchanges a strategy can be
created on), one real round trip at the smallest size, and the guide.

## What the published documentation says (to be confirmed by BX.1)

From BingX's docs (`https://bingx-api.github.io/docs-v3/`), with ccxt's `bingx.py` as a secondary
source. None of it has been seen from a private call yet.

- **Host and signing.** `https://open-api.bingx.com` serves perpetuals, spot and the account. A
  signed request sends every param plus `timestamp` (ms), sorted by key and joined as `k=v&...`,
  with the lowercase hex HMAC-SHA256 of that string as `signature`, and the key in `X-BX-APIKEY`.
  The documented skew is 5 seconds. The docs' prose says lowercase hex and their demo code
  upper-cases it; the probe signs lowercase.
- **Envelope.** `{code, msg, data}`, `code` 0 on success. Business errors usually arrive with HTTP
  200, so `code` is read, never the status. `100419` is an IP outside the key's list, `100413` a
  wrong key, `100001` a bad signature, `100004` a missing permission.
- **Catalogue** (`/openApi/swap/v2/quote/contracts`, public): symbols spelled `SOL-USDT`, USDT and
  USDC settled side by side (`currency`), the base coin in `asset`, `quantityPrecision` and
  `tradeMinQuantity` in the base coin. Quantity is in the base coin, with no contract multiplier,
  unlike OKX. No dated contract is documented.
- **Balance** (`/openApi/swap/v3/user/balance`): one row per coin with `balance`, `equity`,
  `availableMargin`, `usedMargin` and `freezedMargin`, in the coin's own units.
- **Key permissions** (`/openApi/v1/account/apiPermissions`): a list of codes (1 spot trade, 2
  read, 3 perpetual trade, 4 universal transfer, 5 withdraw, 7 sub-account transfer) and the
  key's IP list, documented without the envelope. The account id comes from
  `/openApi/account/v1/uid`.
- **Modes.** Leverage is per symbol and side (`/openApi/swap/v2/trade/leverage`; `side` BOTH in
  one-way mode). Margin type is per symbol (`ISOLATED`, `CROSSED`). Position mode is account-wide
  (`/openApi/swap/v1/positionSide/dual`, `dualSidePosition` as a string).
- **Orders.** `POST /openApi/swap/v2/trade/order`, `MARKET`, quantity in the base coin,
  `positionSide` BOTH and `reduceOnly` in one-way mode, `clientOrderId` of 1 to 40 characters
  (lower-cased by the venue). A stop can ride on the opening as a JSON `stopLoss`
  (`STOP_MARKET`, `workingType` `MARK_PRICE` by default), as on Bybit.
- **Fills** (`/openApi/swap/v2/trade/fillHistory`): `startTs` and `endTs` both required, the last
  7 days only, paged by `pageIndex`, `commission` negative.

## Probe findings (verified live 2026-12-15)

One run of BX.1 from the VPS, with a key carrying read, spot trade, perpetual trade and universal
transfer, bound to two IPv4 addresses. The account held nothing in its perpetual wallet, had no
position, no open order and no SOL-USDT fill in the last 7 days.

- **Signing works as documented**, lowercase hex, over IPv4. The venue's clock was 89 ms behind
  the VPS's.
- **Key permissions are readable**, so BingX can be server-verified like Bybit and OKX.
  `apiPermissions` answers WITHOUT the `{code, msg, data}` envelope, as documented: `permissions`
  as integer codes (`[1, 2, 3, 4]` for this key), `ipAddresses` (2), `apiKey` and `note`. A key
  with code 5 (withdraw) must be refused. Whether codes 1 (spot trade) and 4 (universal transfer)
  are accepted is a policy decision for the key inspector: Bybit's accepted key already carries
  `AccountTransfer`.
- **The account id is `uid`** from `/openApi/account/v1/uid` (7 digits, `accountStatus` 0). The
  balance rows carry the same 7-digit `shortUid` beside a 19-digit `userId`; account uniqueness
  uses `uid`.
- **The v3 balance's field names differ from the docs**: `frozenMargin` and `realizedProfit`,
  where the docs (and the v2 balance) say `freezedMargin` and `realisedProfit`. v3 answers a list
  with one row per settlement coin (USDT and USDC); v2 answers one USDT object. Every amount was
  `0.0000`, so whether `equity` is a USD valuation is still open. Money for perpetuals must sit in
  the perpetual wallet; a deposit elsewhere is invisible to the pool, as on Bybit.
- **Catalogue**: 1,369 perpetuals (1,320 USDT, 49 USDC), every one spelled `COIN-USDT` or
  `COIN-USDC`, so no dated contract. 12 are in status 25 (no new positions) and 146 report
  `apiStateOpen: "false"` (no opening over the API); both must refuse an opening. The quantity
  step is `10^-quantityPrecision` in the base coin: SOL 2 decimals with a 0.04 minimum, BTC 4 with
  0.0001, STX 0 with 11. `size` is not the step (SOL and STX report `1`, BTC `0.0001`) and nothing
  should read it. Every symbol has a 2 USDT minimum (`tradeMinUSDT`).
- **Leverage** is per symbol and side: `longLeverage` and `shortLeverage` (5 and 5 here),
  `maxLongLeverage` 300.
- **Margin type is per symbol** and was `CROSSED` on SOL-USDT: it has to be made `ISOLATED` before
  an opening, as on Binance.
- **The account was in hedge mode** (`dualSidePosition: "true"`). Execution requires one-way mode,
  and the system reads modes without switching them, so the user switches the account to one-way
  in BingX's interface (allowed only with no position and no open order) and the guide says so.
- **The fee** is 0.0005 taker and 0.0002 maker, the same as the catalogue's `takerFeeRate`.
- **An unknown client order id** answers `109421` "order not exist" with no data: a lookup miss,
  to be read with the same care as Binance's lag (CLAUDE.md, "a lookup lags the write").
- **The mark price** (`premiumIndex`, public) answered for SOL-USDT.

Still open, for a write probe with funds in the perpetual wallet: whether the VPS reaches BingX
over IPv6 (the run's first line was not captured), how a one-way short and a flat position read,
whether `equity` is a USD valuation, how a stop attached to the opening reads over REST once
resting and once fired, the leverage and margin-type writes, and the venue's answer to a
duplicate client order id.

## Write probe findings (verified live 2026-12-16)

One `--confirm` run of BX.5 from the VPS on `SOL-USDT`, with 5 USDT in the perpetual wallet,
the account switched to one-way mode by the owner, followed by one `--fills` read.

- **The VPS has an IPv6 route to BingX.** The key is bound to IPv4 addresses, so the IPv4
  binding in `shared/infrastructure/bingx/http.py` is required, not a precaution: left to the
  resolver, a call could leave over IPv6 and be refused.
- **No setting write was needed.** SOL-USDT was already `ISOLATED` at 2x, so the margin-type and
  leverage writes were not exercised and nothing had to be put back.
- **The opening.** A market SELL of 0.05 SOL at 2x (the smallest size meeting both minimums at a
  mark of 53.785), with a `stopLoss` JSON value, was acknowledged with a 19-character order id.
  The signer's URL-encoding of JSON values works. The order read by its client order id
  answered `FILLED`, `executedQty` 0.05, `avgPrice` 53.809, and echoed the client id
  lower-cased.
- **A one-way short reads `positionSide: SHORT` with a POSITIVE `positionAmt`.** The side is in
  `positionSide`, not in the sign: reading the sign as on Binance would take a short for a long.
- **The attached stop rests as its own order** in `openOrders`: `STOP_MARKET`, `stopPrice` as
  sent, `workingType` `MARK_PRICE`, a 19-character order id and NO client order id. It is found
  by symbol and type, not from the opening's client id.
- **The wallet after the opening**: `balance` 5.0000 became 4.9986 (the opening's fee), `equity`
  4.9986 with an unrealized PnL of 0.0000, `availableMargin` 3.6534. `equity` equalled
  `balance` plus the unrealized PnL in USDT, which is weak evidence that it is not a USD
  valuation, since the PnL was zero.
- **A reused client order id is refused**: the reduce-only close carrying the opening's client
  id answered `101400` "clientOrderID request mismatch", and no order was placed. The close went
  again with a fresh id and filled 0.05 at an average of 53.810. So reusing an id with different
  parameters is refused before anything executes. The codes documented for a duplicate
  (`101481`, `109201`) were not seen, and resending the SAME request with the same id was not
  tried.
- **A flat position is not listed**: the positions read answered an empty list after the close.
  An empty read is believed only with the care BX.5 describes, since a read can lag the write.
- **A normal close removes the stop**, as on Bybit and Binance: nothing rested after the close,
  and there was nothing to cancel.
- **Fills** (`allFillOrders`, `tradingUnit` `COIN`) carry, for each order: `amount` (the notional
  in USDT, 2.6905), `commission` (negative, -0.001345, that is 0.0005 of the notional),
  `currency` `USDT`, `price`, `volume` (the base quantity, 0.05), `side`, `symbol`, `type`,
  `orderId`, `filledTm` (an ISO time in UTC) and `filledTime` (the same instant at +08:00),
  `positionSide` `BOTH` (the order's side, not the position's `SHORT`), `onlyOnePosition`,
  `triggerOrderId` (one character), and empty `liquidatedPrice` and `liquidatedMarginRatio`.
  - There is NO fill or trade id, and NO realized PnL: a fill is keyed by its `orderId` and
    time, and PnL comes from the ledger's own fills.
  - `clientOrderId` and `clientOrderID` are both present and EMPTY, although both orders were
    sent with one: a fill is matched to its attempt through the order id.
  - The fee is in USDT on both sides, so the base quantity is untouched by fees, as on Bybit.
- **The run's cost** was 0.00274 USDT: fees 0.00269 (two of 0.001345) and a price move of
  0.00005 against the short.
- **The first run stopped at the fills print**, on a `fee` field that does not exist. The
  safety net then read the position flat and no order resting, and the run ended "ENDED WITH
  PROBLEMS" with nothing left open. Fills are now printed as BingX names them (PR #253).

Still open: how a fired stop reads (order status, the order that fills it, its fill), whether
one market order can produce several fills (and so whether `orderId` plus time is unique), the
margin-type and leverage writes, `equity` with a non-zero unrealized PnL, and the busy and
internal-error codes.

## Stop and history findings (verified live 2026-12-18)

Owner-run on the VPS with the owner's vault key, SOL-USDT, one-way, isolated, 2x.

- **The attached stop rests** as a `STOP_MARKET` on `MARK_PRICE` with no client order id,
  as D4 says. One 0.04 SOL long opened at 55.977 with its stop at 55.915, 0.15% under the mark.
  Ordinary volatility fired it within the 15 minutes.
- **A fired stop is two `STOP_MARKET` orders, both `FILLED`:**
  - **The resting stop**, the one `openOrders` listed, reads `FILLED`, SELL, `executedQty` 0.04
    and `avgPrice` 55.905 by its own id. It holds NO fill and no longer rests.
  - **The order it created** holds the one fill: SELL 0.04 at 55.905, fee 0.001118 USDT.
    `allOrders` lists this order, not the resting stop, and it names the resting stop as its
    `triggerOrderId`. Exactly one order did.
  - **The resting stop's own `triggerOrderId`** names neither the opening nor the created
    order. It names a `STOP_MARKET` SELL, `FILLED`, that holds no fill. It is never followed.
  - The stop's raw row has `mainOrderId` empty, `positionID` reading `0`, and fields
    `stopLoss`, `takeProfit`, `stopGuaranteed`, `triggerOrderId`, `onlyOnePosition` and
    `advanceAttr`, among others.
  - So D4 holds, with one amendment: the fills are read from the order that names the stop,
    found in `allOrders` (#263).
- **The fill** filled 0.01 under the trigger. Triggered on the mark, it fills at the last
  price. The trip cost 0.005118 USDT: fees 0.002238 (0.05% of notional on each side, in USDT)
  and a price move of 0.00288.
- **The history endpoints** (`check_bingx_history.py`, all checks passed):
  - The catalogue serves 1152 USDT perpetuals.
  - The one-minute mark-price candle carries `open`, `close`, `high`, `low`, `volume`,
    `openTime` and `closeTime`. `openTime` is an integer and `close` a string, as
    `parse_candle_close` reads them.
  - `allFillOrders` excludes a fill exactly at `startTs` and includes one exactly at `endTs`.
    Reconciliation reads one window from a padded start, so the exclusive start loses nothing.
  - Fill times arrive in whole seconds.
  - A window over 7 days was NOT refused: it answered with the 2 rows it held. Whether it
    silently trims to 7 days is not known. The client refuses such a window itself.
- **D5 holds as far as seen:** each fill had a distinct id, and each order produced one fill.
- **Still not verified live:**
  - whether one order can produce several fills;
  - `allFillOrders`' row cap and `allOrders`' limit;
  - D8's busy and internal-error codes;
  - the answer to a reduce-only close of a flat position.

  Nothing here exercised an error code, so D8 stands as written.

## Delivery log

### 2026-12-15, BX.1 and BX.2 (PRs #245 and #246)

- **BX.1** (#245) added a script and changed nothing production runs. The owner ran it from the
  VPS; its findings are above.
- **BX.2** (#246, merge `d96820348414`). Gate: `ruff`, `mypy` and the full backend suite exit 0;
  an independent verifier found no blockers.
- **Rehearsal** on a copy restored from a fresh dump of production (7 pools, 12 keys):
  - at 0063 a `bingx` pool was refused by its CHECK;
  - the upgrade took 598 ms and changed no stored row;
  - at 0064 a `bingx` pool was accepted and an unknown exchange's still refused;
  - the downgrade failed while a row named `bingx`, and refused while a BingX key was stored,
    both changing nothing;
  - a downgrade and a second upgrade left every stored row the same.
  The copy and its dump were removed.
- **Deploy** at 18:05 UTC, 125 minutes into the 4h candle: backup, then `alembic upgrade head`.
  Production reached 0064, with 7 exchange CHECKs naming `bingx`, 7 naming `okx` and 7 naming
  `pionex`, and no row naming `bingx`. Both services restarted active. The panel was unchanged
  (bundle `d9dd7256550a`) and answered 200. An unauthenticated `PUT /api/credentials/bingx`
  answered 401. No ERROR, CRITICAL or Traceback line since the restart.

### 2026-12-15, BX.3 (PR #248)

- **BX.3** (#248, merge `c934c8ed47b1`). Gate: frontend tests and lint, `ruff`, `mypy` and the
  full backend suite exit 0.
- **Independent verification** of the read side found no blockers. One advisory was fixed in the
  same PR: a uid is read only from ASCII digits, since `str.isdigit` also accepts superscripts,
  which made `int` raise, and other scripts' digits, which were kept as the account id.
- **Deploy** at 19:41 UTC, 221 minutes into the 4h candle. No migration: production and the code
  both at 0064, with no BingX key and no BingX pool. Both services restarted active. The panel
  bundle `c934c8ed47b1` was built from a clean worktree of `main` and published (pps.6); it
  answered 200 and served that `build.txt`. An unauthenticated `PUT /api/credentials/bingx`
  answered 401. No line naming BingX at WARNING or above, and no ERROR, CRITICAL or Traceback
  line since the restart.
- The privacy policy (`2026-12-15-draft-19`) and the terms (`2026-12-15-draft-5`) went live with
  the deploy, so every user accepts them again before going on.

### 2026-12-16, BX.4 (PR #250)

- **BX.4** (#250, merge `427652c2`). Gate: `ruff`, `mypy` and the full backend suite exit 0.
- **Independent verification** found no blockers. Two advisories were fixed in the same PR: a
  "system busy" or internal-error code is an unknown outcome, never "nothing was moved", and
  balances that cannot be read after an acknowledged transfer are reported as an unknown outcome
  instead of a traceback.
- **No deploy.** No application code path uses the script, so the VPS checkout was pulled as the
  service user and nothing was restarted.
- **Live run**, owner-run on the VPS with the owner's vault key:
  - The preview read all three wallets: USDT free in the funding account, nothing in spot,
    nothing in the perpetual wallet. Nothing was sent.
  - `--confirm` moved 5 USDT from `fund` to `USDTMPerp`. BingX acknowledged it with a 19-character
    transfer id, and the re-read showed the funding account 5 USDT lower and the perpetual wallet
    at exactly 5. So the signed POST with the query in the URL and no body works, and the key's
    universal-transfer permission is enough for it.
  - The funding account reports `free` with 10 decimals; the perpetual wallet reports 4.

### 2026-12-16, BX.5 (PRs #252 and #253)

- **BX.5** (#252, merge `d3acbe22`). Gate: `ruff`, `mypy` and the full backend suite exit 0.
- **Independent verification** found one blocker, fixed in the same PR: an empty position read
  right after the opening was taken as flat, so the safety step would have cancelled the stop of
  a position that had filled. The recheck found it fixed. Advisories left open: an interrupted
  run (Ctrl-C) sends no safety close, and a stop price is formatted as a float, which could read
  in exponent notation for a very small price.
- **Fix** (#253, merge `0a1040d4`): fills are printed as BingX names them, and `--fills` reads
  them without writing. Gate: `ruff`, `mypy` and the full backend suite exit 0.
- **No deploy.** No application code path uses the script; the VPS checkout was pulled as the
  service user and nothing was restarted.
- **Live run**, owner-run on the VPS with the owner's vault key: the preview, then `--confirm`,
  which opened and closed one 0.05 SOL short and stopped at the fills print with nothing left
  open, then `--fills` after #253. The findings are above.

### 2026-12-16 to 2026-12-17, BX.6.1 to BX.6.4 (PRs #255 to #259)

- **Spec** (#255, merge `23fd4110`): BX.6 and BX.7, decisions D1 to D12.
- **BX.6.1** trade client (#256, merge `18fc8b0b`), **BX.6.2** execution adapter (#257, merge
  `5c3785dd`), **BX.6.3** reconciliation readers (#258, merge `68797d8f`), **BX.6.4** pair
  catalogue and mark prices (#259, merge `ec0c077d`). Each gate: `ruff`, `mypy` and the full
  backend suite exit 0.
- **No deploy.** Nothing registers BingX yet (BX.6.5), so production runs none of it.

### 2026-12-18, BX.7 (PRs #260 to #263)

- **Probes** (#260, merge `60c4fa2c`): `check_bingx_stop.py` and `check_bingx_history.py`.
  Gate: `ruff`, `mypy` and the full backend suite exit 0.
- **Live runs**, owner-run on the VPS, pulled as the service user with nothing restarted:
  - the history probe, all checks passing;
  - the stop probe's preview;
  - `--confirm`, whose stop fired. It ended with exit 1 on its one PROBLEM line, that the
    fired stop held no fills by its own id. The position read flat and nothing rested.
- **Link check** (#261, merge `edb44d39`): `check_bingx_stop_fills.py`. Its first run read
  FAIL, because it looked for the link in one direction only.
- **First fix** (#262, merge `cd73d3cf`) followed the resting stop's own `triggerOrderId`. The
  link check's second run showed that link does not hold, so #262 was wrong. No production
  path ran it.
- **Corrected fix** (#263, merge `e4a6a49c`): `read_stop` finds the order naming the stop in
  `allOrders`. Gate: `ruff`, `mypy` and the full backend suite exit 0. The link check then
  read `PASS created order`. The findings are above.
- **No deploy.** BingX is still unregistered.

### 2026-12-19, BX.6.5 (PR #265), deployed with PR #266

- **BX.6.5** (#265, merge `67183125`). Gate: `ruff`, `mypy` and the full backend suite exit 0.
  One concurrency test (`test_archive_vs_allocate_concurrency`) failed once under the full
  suite's load and passed alone and on the batch's rerun; it touches nothing this PR changed.
- **Independent verification** (real orders become possible): no blocker. Advisories left open:
  the reconciliation booking window's 7-day maximum equals BingX's `allFillOrders` limit with
  no margin, and `scripts/probe_credentials.py` has no BingX helper.
- **Deployed with #266** (merge `022f2954`), a signals fix outside this change: a flat signal
  after a flat one (`0 -> 0`, a close whose opening never arrived) failed its `signal.process`
  job on every retry until the watchdog reported it. It is now settled `REJECTED` with
  `NO_POSITION_CHANGE` and one ERROR line naming the strategy. Gate: `ruff`, `mypy` and the
  full backend suite exit 0.
- **Deploy**, owner-run at 16:19 UTC, 19 minutes into the 4h candle: checkout `e4a6a49c` to
  `022f2954`, no migration (production and code both at `0064`), no panel change (the frontend
  is unchanged since the served bundle `c934c8ed`), both services restarted and active. After
  the restart the panel answered 200, the worker's simulated-exchange line named
  `bingx=0.0005`, no line naming BingX was a WARNING or worse, and no ERROR, CRITICAL or
  traceback line was logged. Production held
  one active BingX key and one BingX pool.
- **Next:** one real round trip at the smallest size through the application, then the guide.
