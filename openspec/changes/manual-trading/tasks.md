# Tasks: Manual trading beside the system

What `proposal.md` agreed, built in the order the owner chose on 2026-11-28 (L3): the guide's prototype, then the alert routing, then the automatic booking of a shared close. One branch per PR, cut from an up-to-date `main`. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

The owner's words are quoted as written.

- **S1 A guide section.** Proposal item 1, widened by L3:
  - "Los avisos de subcuenta serían una recomendación de cómo usar la app de estrategias, que van a ir junto con otras recomendaciones y recordatorios/avisos, como por ejemplo un recordatorio para actualizar fechas de vencimiento de alertas de TradingView para usuarios con planes inferiores a premium. Como no va a ser un único aviso, conviene pensarlo como una seccion que abarque variaos aspectos que ayuden al usuario"
  - The sub-account advice (L2): "recomendarles la subcuenta, o en su defecto, evitar operar los pares de estrategias con posiciones abiertas, debido a estos problemas que se pueden generar, con la debida explicación del comportamiento de los exchanges en esas situaciones. Habrá que decidir donde proveer estos avisos y recomendaciones de manera cómoda en el panel. Si un aviso o recomendación corresponde a uno o algunos exchange en particular, también aclararlo."
  - A sub-account is recommended, never required (proposal item 1).
  - Prototype first; the approved prototype is the spec.
  - TradingView, read 2026-11-28: a standard alert lives at most two months (Basic one month, Essential and Plus two); open-ended alerts are for Premium and Ultimate only; no source says TradingView warns before an alert expires. Sources: https://www.tradingview.com/support/solutions/43000520149-introduction-to-tradingview-alerts/, https://www.tradingview.com/support/solutions/43000688759-i-upgraded-to-the-premium-plan-but-my-alerts-still-expiring-in-2-months/, https://www.tradingview.com/pricing/.
- **S2 Reconciliation still reads the whole pool.** Proposal item 2. An invariant of S3, not a change.
- **S3 The alert is routed by whether the system ever touched the symbol.** Proposal item 3, as agreed there on 2026-11-27.
- **S4 A full close shared by several allocations is booked automatically.** Proposal item 4, as agreed there on 2026-11-27.

## Tasks

- [x] MT.0 (S1) The guide's prototype: ex17 in `openspec/changes/panel-redesign/visual/project/Redesign.html`, beside the panel's other screens. Route: inline, by the parent. Rendered with headless Edge before the owner sees it.
  - Drafted 2026-11-28: a Guide entry in the sidebar; a Reminders card (the TradingView alert expiry dates an author enters, with a notice 7 days before and on the day); the recommendations by topic, foldable, each naming the exchanges it applies to. Rendered with headless Edge at 1400 and 1600 px. Approved with the Reminders (L4).
- [ ] MT.1 (S1) The guide in the panel, as the approved ex17. Waits on MT.0's approval.
- [x] MT.2 (S2, S3) The alert routing. Contract first, from a mapping of `reconciliation/` and `notifications/`.
  - Mapped 2026-11-28 by a read-only Sonnet explorer. What it found:
    - `attention.py:sort_confirmed` has two callers: `AnnounceNeedsOwner` (the Telegram ERROR and the daily reminder) and `ReadConfirmed` (`GET /reconciliation/confirmed`, which feeds the nav badge, the Discrepancies page and the admin's Notifications feed).
    - `GET /reconciliation/discrepancies` (the raw list) and the key-delete exposure guard read the rows without it.
    - `ConfirmedRow` carries no user, pool or symbol, so "touched" must be an input.
    - Attempts and ledger rows carry `user_id`, `exchange`, `venue`, `settlement_currency` and a raw `symbol`, no `pool_id`; `market_spellings` gives the SQL spelling set; a live fill is one whose `exchange_fill_id` does not start with `fake-fill-`.
  - **Contract, approved by the owner (L5).** Route: one Sonnet writer (the long-session backstop of the parent), then the parent's full gates, then an independent verifier.
    - "Touched" is computed at read time, no migration: one batched query per read answers, for the open `NO_MATCHING_ALLOCATION` rows, whether the row's user has on that `(exchange, venue, settlement_currency)` and market any execution attempt (any status, as S3 says "any execution attempt") or any live ledger fill, ever, matched through `market_spellings`. It takes no advisory lock.
    - `ConfirmedRow` gains `touched`; `to_confirmed_row` fills it; `attention.py` returns a new group, `USER_ONLY`, for a CONFIRMED, unresolved `NO_MATCHING_ALLOCATION` that was never touched. Every other row is routed as today.
    - `USER_ONLY` rows reach no operator surface: not the Telegram ERROR, not the daily reminder, not `needs_owner` (so not the badge, the Discrepancies page or the admin's feed), and not the raw `GET /reconciliation/discrepancies` list.
    - The row's own user gets a quiet Notice in the feed: kind `NOTICE`, event `MANUAL_POSITION`, id `manual:<discrepancy id>`, the exchange, the pair and when it was confirmed. It disappears when the row resolves (the position closed). No push. An admin who trades by hand gets it as a user.
    - What fails without a log line: `AnnounceNeedsOwner` logs at INFO how many rows it routed to their users, by id, so a real orphan sent the wrong way still leaves a trace. A failed touched query fails the read, as any read today; it never falls back to "never touched".
    - Unchanged: the scan, the classification, the resolution, the key-delete guard (an open row still blocks deleting that key) and the user's own mark on an open position.
    - Privacy: the Notice shows a user their own position, which the panel already shows them. No new sharing, so no privacy version bump.
    - Risk: items 2 and 6 (the operator alert is a guard, and one silenced by mistake would hide a real orphan with no failing test); an independent verifier after the gates.
  - **Built** (`ff3758ba`), by a Sonnet writer, RED first on assertions; the tests that passed at once were proven by mutation (the rehearsal filter, the user, pool and market match, the dry-run guard, the user filter, "all touched" and "none touched"):
    - `SqlAlchemyTouchedMarkets`: one `UNION` over `execution_attempts` and live `ledger_entries`, matched through `market_spellings`, no lock; tested on real PostgreSQL with a different spelling on each side.
    - `AttentionGroup.USER_ONLY` (`is_user_only`), skipped by `AnnounceNeedsOwner`, `ReadConfirmed` and `GET /reconciliation/discrepancies` (filtered before the limit; resolved history stays).
    - The Notice: `SqlAlchemyManualPositionSource`, event `MANUAL_POSITION`, the same dry-run rule as the admin's discrepancy source (nothing under the brake). The admin gets it as a user, and no DISCREPANCY item for the same row.
    - The confirmed route's statement count went from 5 to 6: the touched question, asked once whatever the number of rows.
    - The writer wrote parts of two test files with shell scripts, against the rule; the verifier read them and found them clean.
  - **Gates:** backend `ruff` 0, `mypy src` 0 (427 files), `pytest` exit 0; frontend `npm run lint` 0, `vitest` 185 files and 4371 tests.
  - **Independent verifier:** S2 and S3 PASS, every contract bullet PASS, no blockers. A differential of `sort_confirmed` over 192 combinations: with touched rows the output equals the baseline's; untouched, only the 12 CONFIRMED, unresolved NO_MATCHING_ALLOCATION cases change. The baseline's router tests run on the new code fail only on the 4 untouched rows they seed. Advisories:
    - Committed as regression tests by the parent: one INFO line per run (the test's name promised it, its body did not check it), and a manual row that becomes touched is announced on the next run. Both proven by mutation.
    - "Touched" only grows. Hard-deleting attempts or ledger rows (the PNUT precedent) would make a market untouched again and silence it.
    - The INFO line repeats at every booking-prepare run while a manual position stays open.
    - `status=resolved` on `/discrepancies` still asks the touched question: one statement, harmless.
  - *Delivered 2026-11-28 as PR #156*, eight commits: the prototype (MT.0), the mapping and the contract (L4, L5), MT.2, its two regression tests and the record of the build. The owner merged it with a merge commit, `651c0336dd6f`.
    - **Deploy, run by the owner**, by `deploy_651c0336dd6f.sh`, at 17:34 UTC (94 minutes into the 4h candle). No migration: 0 files under `backend/migrations` changed since `f76014f079db`, and production read `0048`.
      - Open confirmed `NO_MATCHING_ALLOCATION` rows before the restart: 0.
      - Both services restarted, `strategy-api` and `strategy-worker` `active`.
      - The bundle (pps.6), built from a clean worktree of `origin/main` at `651c0336dd6f`: 29 entries, SHA-256 `26faf92d9a7f2dc2a6868aacb8f83e5afb01aab8c6f829f8aa1eacbf53d11a5b`. The VPS answered the checksum `OK`, `readable`, `bundle 651c0336dd6f`, `panel: 200 text/html`.
      - `401` without identity on `/api/notifications` and on `/api/reconciliation/discrepancies`, and 0 ERROR, CRITICAL or Traceback lines since the restart.
- [x] MT.3 (S4) The automatic booking of a shared close. Contract first.
  - Mapped 2026-11-28 by a read-only Sonnet explorer. What it found:
    - The scan already classifies a flat venue under several allocations as `ATTRIBUTABLE_FULL_CLOSE`; the row carries the allocations' ids and their TOTAL net, not each one's.
    - "Several allocations" is refused in four layers that change together: `prepare_booking.py` (`SEVERAL_ALLOCATIONS`), the CHECK `ck_booking_proposals_single_allocation` (migration 0023), `approve_booking.py`'s freshness test (`open_allocation_ids == (proposal.allocation_id,)`), and `attention.py`'s NEEDS_OWNER reason.
    - A proposal names one allocation and one `client_order_id` (`vnu:{exchange}:fill:{earliest fill id}`, globally unique); a VENUE attempt closes exactly one allocation.
    - `ux_ledger_exchange_fill` is unique on (user, exchange, venue, `exchange_fill_id`), and "unrecorded" means that exact id is absent. One venue fill cannot today be written as one row per allocation.
    - Approval takes the proposal's row lock only, no pool lock (decided in `book-venue-closes`); races are settled by the two unique constraints, the in-flight close check and the system order ids, both per one strategy today.
    - The USD rate is read at approval time, as for every venue booking today. No booking writes a safety event or ends a LEAVING subscription.
  - **Contract, approved by the owner (L6).** Route: one Sonnet writer (the long-session backstop of the parent), then the parent's full gates, then an independent verifier.
    - **When.** A confirmed `ATTRIBUTABLE_FULL_CLOSE` with two or more open allocations, all on the same side, is booked automatically, through the same sweep, approval and writer as a single allocation. Every refusal that applies to a single allocation applies here (window, market, unrecorded fills, the exact sum of the fills against the delta, no order id, a system order's fill), and in addition:
      - allocations on opposite sides: refused, `OPPOSITE_SIDES`, to the operator as today's `SEVERAL_ALLOCATIONS` (that reason is no longer produced);
      - a fill whose fee is in the base coin: refused, `BASE_FEE_SHARED`, to the operator (it changes each net by a fee share; the futures venues charge in USDT, so it is not expected);
      - any of the strategies with a close in flight, or a system order among the fills: refused as today, now checked for every allocation.
    - **The split.** Each allocation takes its own net: the shares of the fills add up, per allocation, to exactly its net, and per fill, to exactly the fill. Shares are proportional to the nets, at the ledger's precision (`1e-18`); the last fill takes each allocation's remainder and the last allocation takes each fill's remainder, so nothing is invented or lost. A share of zero is not written. The fee is split by the same shares; the price is the fill's, so all allocations close at the same average price.
    - **The ledger.** Each share is a ledger row carrying the venue's own fill id. The unique constraint becomes (user, exchange, venue, `exchange_fill_id`, `allocation_id`): one fill may be written once per allocation, never twice for the same one. "Unrecorded" stays "no row with that id", so a fill booked to any allocation is never booked again.
    - **The proposal.** One proposal per discrepancy, as today, holding its shares in a new table `booking_proposal_shares` (proposal, allocation, strategy, fill, quantity, fee). The CHECK allows either one allocation, as today, or a shared proposal whose shares name exactly the observed allocations. Approval writes, in one transaction or not at all, one attempt per allocation (`origin=VENUE`, `cause=MANUAL`, `closes_allocation_id` that allocation, `client_order_id` the proposal's with `#<n>`), and its share rows.
    - **Freshness at approval:** the discrepancy still open and confirmed, the same kind and nets, the same set of allocations, every allocation's net unchanged, no close in flight on any of their strategies.
    - **Migration 0049:** the shares table, the relaxed CHECK and the widened ledger constraint. No existing row changes. Rehearsed on a throwaway database restored from a fresh backup before production migrates.
    - **What fails without a log line:** each shared booking logs at INFO the discrepancy, the allocations and their quantities (no price, no fee, no e-mail); each new refusal is logged as today's refusals are, and reaches the operator through `announce_needs_owner`.
    - Unchanged: the single-allocation path, the scan, the USD rate read at approval, no safety event, no LEAVING subscription ended (as today for any venue booking).
    - Risk: items 1 (a migration and ledger rows), 4 (concurrent approval and closes), and 6; an independent verifier after the gates.
  - **Built** (`20dd1712`), by a Sonnet writer cut off by the usage limit near the end; its report, with the RED evidence, was lost. The parent found the tree complete (focused tests, `ruff` and `mypy` green), updated `openspec/specs/venue-close-booking/spec.md`, and committed. The verifier then proved the new tests non-vacuous by mutation.
    - `domain/close_split.py`: the exact split; `application/shared_close.py:shares_problem`, asserted where a proposal is written and again at approval; `application/read_allocation_nets.py`, the per-allocation nets through the scan's `ledger_by_market` (made public, unchanged).
    - Migration `0049_shared_close_bookings`: `booking_proposal_shares`, `ck_booking_proposals_allocation_observed` in place of the single-allocation CHECK, and `ux_ledger_exchange_fill` widened to the allocation; downgrades refused while a shared proposal or a fill under two allocations exists.
    - **Deviation from the contract, recorded:** opposite sides do not reach the owner at confirmation as `SEVERAL_ALLOCATIONS` did. The scan's row carries only the total net, so the sweep refuses with `OPPOSITE_SIDES`, and the owner is told as NOT_BOOKED after the 300 s grace (plus up to one 60 s sweep), with the Telegram ERROR and the reminder naming `OPPOSITE_SIDES`. After a restart the first sweep refuses it again before announcing. The panel shows the generic NOT_BOOKED; the `SEVERAL_ALLOCATIONS` copy stays for old clients and is no longer shown.
    - `f99b4a4a`: the strategy-history guard counts `fk_booking_proposal_shares_strategy` under `ledger_entries` (a share names an allocation whose ledger rows of the same strategy already block its deletion). Its three guard tests failed first on assertions.
  - **Gates:** backend `ruff` 0, `mypy src` 0 (430 files), `pytest` exit 0. No frontend file changed.
  - **Independent verifier:** every contract bullet and S4 PASS, no blockers.
    - Its own probe of the split: about 12,000 random cases (2-7 allocations, 1-17 fills, 1e-18 up to 1e25 units, longs and shorts, shuffled), both sums exact every time; about 6% refused as `SPLIT_REFUSED`, all with nets and fills under about 1e3 units of 1e-18, never a wrong split.
    - The baseline's reconciliation and strategies tests on the new code: 9 failures, all the requested change.
    - No writer of `ledger_entries` other than the shared close can record one fill under two allocations: settle and the stop watcher record only their own order's fills under their own allocation.
    - Mutations killed: the split's checks, one savepoint per attempt, freshness per allocation, in-flight on the second strategy, a newly opened allocation, the INFO quantities, the `#n` numbering, the history mapping.
    - Advisories:
      - A1, a fired stop over two allocations booked as a manual close: checked by the parent, and prevented. The scan does not confirm a flat market while a stop for it RESTS (subscriber-safety SS.7), and a stop the watcher refuses stays RESTING, so the shared close never books it; the watcher's ERROR tells the operator.
      - A3, the approval-time re-check of the stored shares had no test: committed by the parent (`test_stored_shares_that_no_longer_add_up_make_the_proposal_stale`), proven by mutation.
      - A4: the explicit downgrade refusals duplicate the restored constraints; the tests' `match=` cannot tell which fired. Left as is.
      - A5: approval takes key-share locks on several reservations in id order; no path locks them in another order.
  - *Delivered 2026-11-28 as PR #158* (merge `b6336b229d18`), six commits: the mapping and the contract (L6), MT.3, the strategy-history guard, the regression test of the stored shares, and the record. Rebased onto `main` after PR #157; the one conflict, in this file, kept both records.
    - **Rehearsal, run by the owner**, by `rehearse_0049.sh`, on a copy restored from a fresh backup (`pre-0049-rehearsal-20261128T220952Z.dump`, 4.2M): 0048 → 0049 → 0048 → 0049, the schema exactly as expected at each step, and every existing row unchanged at each step (fingerprint of every table but the new one). Production holds no booking proposal, so the probes of the shares table and of the refused downgrade were skipped; the migration's tests cover both on real PostgreSQL.
    - **Deploy, run by the owner**, by `deploy_b6336b229d18.sh`, at 22:10 UTC (130 minutes into the 4h candle). No frontend change, so no bundle; the panel still serves `651c0336dd6f`.
      - Backup `pre-0049-20261128T221055Z.dump` (4.2M); 0 pending booking proposals before the migration.
      - Production at `0049`: `booking_proposal_shares` present and empty, CHECKs single/observed 0/1, `ux_ledger_exchange_fill` on (user_id, exchange, venue, exchange_fill_id, allocation_id).
      - Both services restarted, `strategy-api` and `strategy-worker` `active`; `401` without identity on `/api/reconciliation/discrepancies`, and 0 ERROR, CRITICAL or Traceback lines since the restart.

## Log

- L1 (2026-11-12 and 2026-11-27, owner): the words quoted in `proposal.md`, "What the owner decided".
- L2 (2026-11-27, owner): "Vamos a tener que recordar con respecto a los usuarios, entre otras cosas, recomendarles la subcuenta, o en su defecto, evitar operar los pares de estrategias con posiciones abiertas, debido a estos problemas que se pueden generar, con la debida explicación del comportamiento de los exchanges en esas situaciones. Habrá que decidir donde proveer estos avisos y recomendaciones de manera cómoda en el panel. Si un aviso o recomendación corresponde a uno o algunos exchange en particular, también aclararlo."
- L3 (2026-11-28, owner, on the order proposed after `panel-redesign` closed: the sub-account advice's prototype, then the alert routing, then the automatic booking): "Si, dale con ese orden. Los avisos de subcuenta serían una recomendación de cómo usar la app de estrategias, que van a ir junto con otras recomendaciones y recordatorios/avisos, como por ejemplo un recordatorio para actualizar fechas de vencimiento de alertas de TradingView para usuarios con planes inferiores a premium. Como no va a ser un único aviso, conviene pensarlo como una seccion que abarque variaos aspectos que ayuden al usuario"
- L4 (2026-11-28, owner, on ex17 and on whether the Reminders, a new stored date per strategy, go in now): "Si, con los Recordatorios incluidos. Y de paso te consulto: así como unificamos los avisos de Eventos de seguridad con Notificaciones, estaría bien unificar Discepancias con Notificaciones también? Ya que ya hay un tipo de aviso que solo ve el admin, o eso tengo entendido". Checked: the admin's feed already carries the discrepancies that need the owner (`ReconciliationDiscrepancySource`, admin only), each linking to `/discrepancies`.
- L5 (2026-11-28, owner, on the MT.2 contract and on folding Discrepancies into Notifications, which the assistant advised to decide after MT.3, once the volume left is known): "Dale apruebo, y después de MT.3 decidimos si unificamos"
- L6 (2026-11-28, owner, on the MT.3 contract: shared closes of same-side allocations booked automatically, shares at the ledger's precision, the ledger constraint widened to one fill per allocation, migration 0049): "Dale, apruebo"
- L7 (2026-11-28, owner, on folding Discrepancies into Notifications, after MT.3; the assistant found the notice already unified, a `DISCREPANCY` item for the admin, and advised keeping the page as the admin's work view): "Si, dejémoslo así." Decided: the Discrepancies page stays; nothing is folded.
