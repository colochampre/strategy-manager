# Venue-Close-Booking Specification

## Purpose

Prepares, approves, and rejects booking proposals for venue-originated fills that disagree with the ledger, backing a multi-step workflow where fills detected by the reconciliation scan are reviewed and manually attributed to ledger allocations before being recorded.

## Requirements

### Requirement: Proposal Prepared From a Frozen Snapshot, At Most One Pending
PrepareBooking MUST create a proposal only from a CONFIRMED attributable
discrepancy, freezing an IMMUTABLE snapshot: pool
`(exchange, venue, settlement_currency)`, symbol, strategy_id, allocation_id,
side, quantity, the fetched venue fills (`exchange_fill_id` each), and the
Observation triple. Prepare MUST write nothing to `ledger_entries` or
`execution_attempts`. At most one PENDING proposal MAY exist per discrepancy.

- GIVEN a confirmed discrepancy, WHEN prepared, THEN the proposal's frozen fields match what was observed and no ledger/execution row changed.
- GIVEN a proposal already PENDING for a discrepancy, WHEN prepare runs again, THEN no second PENDING proposal is created.

### Requirement: Approval Is Manual and Freshness-Checked
Nothing reaches `ledger_entries`/`execution_attempts` for a venue-originated
fill without an explicit owner approval (actor, time recorded). Approval MUST
refuse, writing nothing and marking the proposal SUPERSEDED, when the
discrepancy is no longer OPEN+CONFIRMED, its current Observation differs from
the frozen one, or an execution attempt is SUBMITTED for the allocation.

- GIVEN a PENDING proposal untouched since freezing, WHEN approved, THEN it proceeds to write.
- GIVEN the discrepancy moved since freezing, WHEN approval is attempted, THEN it is refused, nothing is written, and the proposal becomes SUPERSEDED.

### Requirement: Approval Appends Exactly Once, Replay-Safe
Approving a PENDING proposal MUST append exactly one `execution_attempts` row
(`origin='VENUE'`, `status='FILLED'`, a deterministically synthesized
`client_order_id`) and its fills via the existing `RecordFill`, honoring
`UNIQUE(exchange, venue, exchange_fill_id)`. Replaying the same approval MUST
insert nothing further: a `client_order_id` or `exchange_fill_id` collision
MUST be treated as an expected outcome — mark the proposal SUPERSEDED, never
fail the job.

- GIVEN a first approval, WHEN it runs, THEN one attempt row and N ledger rows are written and the symbol's strategy net returns to zero.
- GIVEN the same approval replayed, WHEN it runs again, THEN zero rows are written and the result is ALREADY_DECIDED, not an error (the first approval already moved the proposal out of PENDING).
- GIVEN an approval whose write collides on `client_order_id` or `exchange_fill_id`, WHEN it runs, THEN zero rows are written and the proposal becomes SUPERSEDED, not an error.

### Requirement: Rejection Writes Nothing and Requires a Reason
Rejecting a PENDING proposal MUST require a reason, MUST write zero ledger
rows, MUST set the proposal REJECTED with actor/time, and MUST leave the
discrepancy OPEN and CONFIRMED — rejection is a statement about the
attribution, not about the disagreement.

- GIVEN a reason, WHEN rejected, THEN the ledger is untouched and the discrepancy stays OPEN/CONFIRMED.
- GIVEN no reason supplied, WHEN reject is attempted, THEN it is refused.

### Requirement: Proposal Expiry
A PENDING proposal MUST expire to EXPIRED after a configurable window
(default 24h) and remains re-proposable on a later scan.

- GIVEN a proposal older than the configured window, WHEN checked, THEN it is EXPIRED and not approvable, and a fresh proposal may be prepared next scan.

### Requirement: DRY_RUN Refuses Booking Entirely
Under `DRY_RUN`, prepare MUST create zero proposals, and approve/reject MUST
explicitly refuse with a logged reason — never a silent 404 on an empty table.

- GIVEN `DRY_RUN=true`, WHEN prepare, approve or reject is invoked, THEN each explicitly refuses and logs why.

### Requirement: Admin Endpoints Require the Bearer Token, Never Bundled
List-pending, approve and reject MUST require the existing `ADMIN_API_TOKEN`
bearer, mounted at router level. The token MUST be entered once by the
operator and held client-side; it MUST NEVER be embedded via
`import.meta.env` or any other mechanism into the built frontend bundle.

- GIVEN no bearer token, WHEN any booking endpoint is called, THEN the request is refused before handler logic.
- GIVEN the built frontend bundle, WHEN inspected, THEN it contains no token string.

### Requirement: Approved Booking Clears the Existing-Position Guard
Once approved, the strategy's ledger net on the booked symbol MUST return to
exactly zero, so a later signal on that symbol is evaluated by the
Existing-Position Guard (capital-allocation) as holding nothing and MUST NOT
be classified GHOST for that close.

- GIVEN an approved booking zeroing a strategy's net on a symbol, WHEN the next signal for that symbol arrives, THEN the guard proceeds instead of refusing GHOST.

### Requirement: Single Allocation Per Booking Proposal (added during apply, 2026-09-23/24; superseded by manual-trading MT.3, 2026-11-28)
Until manual-trading MT.3, a booking proposal was prepared ONLY when a discrepancy had exactly ONE open allocation, and `ck_booking_proposals_single_allocation` enforced it. MT.3 (migration 0049) replaces that rule with the shared close below; the single-allocation path is unchanged.

- GIVEN a CONFIRMED discrepancy with exactly one open allocation, WHEN prepared, THEN a proposal is created, exactly as before.

### Requirement: Shared Close Over Several Allocations (manual-trading MT.3, 2026-11-28)
A full close over two or more open allocations of one user on one market, all on the same side, MUST be prepared as ONE proposal whose shares (`booking_proposal_shares`) give each allocation exactly its own net and each venue fill exactly its own quantity. Shares are proportional to the nets at the ledger's precision (1e-18); the last fill takes each allocation's remainder and the last allocation takes each fill's remainder; a zero share is not written. The fee is split in the same proportion; every share keeps its fill's price and the venue's own fill id. `ck_booking_proposals_allocation_observed` replaces the single-allocation CHECK, and the ledger's `ux_ledger_exchange_fill` covers the allocation too, so one venue fill may close several allocations but is never recorded twice for the same one.

- GIVEN allocations on opposite sides, WHEN prepare runs, THEN it is refused (`OPPOSITE_SIDES`), logged, and reaches the owner as NOT_BOOKED.
- GIVEN a fill whose fee is in the base coin, WHEN a shared close is prepared, THEN it is refused (`BASE_FEE_SHARED`).
- GIVEN a close in flight on ANY of the allocations' strategies, or a fill of an order this system placed, WHEN prepared or approved, THEN it is refused or stale.
- GIVEN an approval, WHEN it writes, THEN one VENUE attempt per allocation (`client_order_id` the proposal's with `#<n>`) and its share rows are written in one transaction, all or none, and every allocation's net becomes exactly zero; one INFO line names the discrepancy, the allocations and their quantities.
- GIVEN any allocation's net, the set of allocations, or a close in flight changed since the proposal, WHEN approved, THEN the proposal is stale and nothing is written.

### Requirement: Matched Fill Requires Exchange Order ID (added during apply, 2026-09-23/24)
Every matched fill in a booking proposal MUST carry the venue's order ID (`exchange_order_id`), because `ledger_entries.exchange_order_id` is NOT NULL and approval could not record the fill otherwise. A discrepancy whose matched fills include one without a venue order ID (a liquidation may carry none) is refused at prepare time: no proposal row is written and a WARNING is logged. Approval refuses such a fill too, as a second guard.

- GIVEN a venue fill matched against the ledger without an exchange_order_id, WHEN prepare runs, THEN no proposal is created and a WARNING is logged.

### Requirement: Refusal Logging (added during apply, 2026-09-23/24)
Every condition that prevents a proposal from being PREPARED MUST log exactly one WARNING naming the discrepancy and the reason, and MUST write no proposal row. The conditions are: a sum that does not equal the delta, mixed sides, zero unrecorded fills, a fill window over the maximum span, a fill whose market differs from the discrepancy's market key, a failed venue fetch, more than one open allocation, and a fill without a venue order ID. Every approval or rejection that does not succeed (ALREADY_DECIDED, SUPERSEDED, EXPIRED, DRY_RUN) MUST also log a WARNING naming the proposal. Of those outcomes, SUPERSEDED and EXPIRED commit the proposal's state change, and none of them writes to `ledger_entries` or `execution_attempts`.

- GIVEN any prepare refusal condition, WHEN prepare runs, THEN a single WARNING is logged and no proposal row is written.
- GIVEN an approval refused as SUPERSEDED, WHEN it runs, THEN a WARNING is logged, the proposal is marked SUPERSEDED, and no ledger or execution row is written.

### Requirement: Endpoint Status Codes (added during apply, 2026-09-23/24)
Approve and reject endpoints MUST return 2xx only when the proposal moves to APPROVED or REJECTED respectively. ALREADY_DECIDED, SUPERSEDED, and EXPIRED states MUST return 409 Conflict with the state change committed. DRY_RUN mode MUST return 503 Service Unavailable. Unknown proposal ID MUST return 404 Not Found.

- GIVEN an approval request on a PENDING proposal with valid freshness, WHEN approve succeeds, THEN the response is 2xx.
- GIVEN an approval request on a proposal no longer PENDING, WHEN approve runs, THEN the response is 409 and the state change is committed.
- GIVEN any booking request under DRY_RUN, WHEN the endpoint is called, THEN the response is 503.
- GIVEN a proposal ID that does not exist, WHEN approve or reject is called, THEN the response is 404.

### Requirement: Fill-Window Bounds and Pagination (added during apply, 2026-09-23/24)
The fill window is `[first_observed_at − pad, now]` and MUST NOT exceed the venues' maximum span of 7 days, probed live on both venues. A longer window MUST be refused with a WARNING, never truncated. Pagination on Binance MUST advance `startTime` to the last trade's time, inclusive, and deduplicate by `exchange_fill_id`. A full page that yields no new IDs MUST raise, and so MUST reaching the page bound, never truncate. Bybit funding executions MUST be excluded. Unknown `execType` values MUST raise an error.

- GIVEN a discrepancy whose fill window would exceed 7 days, WHEN prepare runs, THEN it is refused with a WARNING and no window is fetched.
- GIVEN Binance pagination, WHEN advancing to the next page, THEN `startTime` is set to the last trade's time (inclusive) and duplicates are discarded.
- GIVEN a full Binance page whose trades all share one millisecond and add no new IDs, WHEN paginating, THEN an error is raised rather than dropping trades.
- GIVEN Bybit fills including funding executions, WHEN parsed, THEN funding rows are excluded.
- GIVEN an unknown `execType` value from any venue, WHEN the response is parsed, THEN an error is raised.

### Requirement: A Flat Futures Venue No Real Fill Could Book Is Closed By The System (manual-trading MT.5a, 2026-11-29)
A CONFIRMED, unresolved `ATTRIBUTABLE_FULL_CLOSE` of a FUTURES pool (venue `usdt-m`) that is still unbooked `RECONCILIATION_RECONCILED_CLOSE_GRACE_SECONDS` (default 3600) after it was confirmed MUST be closed in the ledger by the system itself, as a reconciled close, after booking from real venue fills has had its chance (the same job runs `PrepareBooking` and `AutoBookPending` first). It MUST NOT run while a protective stop RESTS on that market, nor while a booking proposal covers the discrepancy (a PENDING one, or an APPROVED one that froze the row's current observation). Spot pools are unchanged. No order is sent.

Inside the user's pool advisory lock (the key `AllocateCapital` takes, `LockKey`; pool lock first, then row locks), the discrepancy, the protective stops and the proposals MUST be read again, the venue MUST be read again and the market MUST still read flat, and the ledger's open allocations MUST still be exactly the discrepancy's, with exactly its net. Otherwise nothing is written and one log line says why (`DISCREPANCY_MOVED`, `PROPOSAL_COVERS`, `STOP_RESTING`, `NO_VENUE_READER`, `VENUE_READ_FAILED`, `VENUE_NOT_FLAT`, `LEDGER_MOVED`).

For each open allocation on the market, in one SAVEPOINT through the existing booking writer, the system MUST write one VENUE `execution_attempts` row (FILLED, `cause = 'RECONCILED'`, `closes_allocation_id` set, a unique `client_order_id` `reconciled-<discrepancy>#<n>`) and one `ledger_entries` row closing the allocation's net: the opposite side, the net's absolute quantity, fee 0 in the settlement currency, `filled_at` the instant the flat venue was first observed, `usd_rate_at_fill` resolved as a venue booking resolves it. The price is the close of the 1-minute MARK-price candle of the minute the flat venue was first observed, read from the venue's public endpoint with no key (Binance `GET /fapi/v1/markPriceKlines`, Bybit `GET /v5/market/mark-price-kline`, category `linear`); if that read fails, the current mark price. The source is recorded in the ids: `exchange_fill_id` and `exchange_order_id` are `reconciled-candle-<discrepancy>` or `reconciled-mark-<discrepancy>`. If both reads fail, nothing is booked, a WARNING says so and the next run tries again. A reconciled fill is a LIVE fill: it counts for the touched-market question, for the opposite-position read and for PnL, and the read models flag it (`estimated_price`).

Every close logs one WARNING naming the discrepancy, the user, the allocations, the market, the pool, the price source and the price, and never an e-mail or a secret. The user whose allocation it was gets a quiet notice (`RECONCILED_CLOSE`); the admin gets nothing unless the close has not happened by the grace plus 15 minutes.

- GIVEN a futures `ATTRIBUTABLE_FULL_CLOSE` confirmed an hour ago, no resting stop, no proposal, the venue still flat and the ledger as the scan saw it, WHEN the booking job runs, THEN each open allocation has one `RECONCILED` attempt and one ledger row at the candle close, `filled_at` the first-observed instant, and every net is zero.
- GIVEN the same row one second inside the grace, WHEN the job runs, THEN nothing is written and no remote read is made.
- GIVEN a protective stop RESTING on the market, or a booking proposal covering the discrepancy, WHEN the job runs, THEN nothing is written.
- GIVEN the venue reports a position on the market inside the lock, or a real fill landed in the ledger while the close waited for the lock, WHEN the close re-reads, THEN nothing is written and one line says why.
- GIVEN the candle cannot be read, WHEN the job runs, THEN the current mark price prices it and the ids say `reconciled-mark-`; GIVEN neither can be read, THEN nothing is booked and the next run retries.
- GIVEN two open allocations on the market, WHEN the close runs, THEN each is closed by its own net, with its own attempt and ledger row.
- GIVEN a spot pool, WHEN the job runs, THEN it behaves as before.
- GIVEN migration 0050 applied and a `RECONCILED` attempt present, WHEN it is downgraded, THEN the downgrade refuses.
