# Tasks: BingX

BingX USDT-margined perpetuals as a fourth venue beside Binance, Bybit and OKX. Task MV.1 of
`openspec/changes/more-venues/`, whose specs S1-S3 apply here unchanged. Branch per PR from an
up-to-date `main`. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

- **S1** A user trades a strategy on BingX as on Binance, Bybit and OKX today (more-venues S1).
- **S2** Every rule that holds on the other venues holds on BingX (more-venues S2).
- **S3** The privacy policy and the terms name BingX, with the versions bumped (more-venues S3).

## Tasks

- [ ] BX.1 Read-only probe (`backend/scripts/check_bingx_read.py`). The vault cannot hold a BingX
  key yet, so the probe asks for the key at the terminal, stores nothing, sends only GETs over
  IPv4, and prints no secret, account id, IP address, or order or trade id. Its pure parts (the
  signature, the redaction, the permission names) are tested in
  `tests/scripts/test_check_bingx_read.py`. Owner-run from the VPS; findings recorded below.

Later tasks are planned from the probe's findings, in the more-venues order: domain and storage,
adapters, panel, one real round trip, privacy and terms.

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

What the docs leave open, for the probe or later runs: whether the VPS reaches BingX over IPv6,
how a short reads in one-way mode and how a flat position reads, the code for an unknown client
order id, how a fired attached stop reads over REST, and whether `equity` is a USD valuation.

## Delivery log
