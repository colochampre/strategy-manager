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
- [ ] MT.3 (S4) The automatic booking of a shared close. Contract first.

## Log

- L1 (2026-11-12 and 2026-11-27, owner): the words quoted in `proposal.md`, "What the owner decided".
- L2 (2026-11-27, owner): "Vamos a tener que recordar con respecto a los usuarios, entre otras cosas, recomendarles la subcuenta, o en su defecto, evitar operar los pares de estrategias con posiciones abiertas, debido a estos problemas que se pueden generar, con la debida explicación del comportamiento de los exchanges en esas situaciones. Habrá que decidir donde proveer estos avisos y recomendaciones de manera cómoda en el panel. Si un aviso o recomendación corresponde a uno o algunos exchange en particular, también aclararlo."
- L3 (2026-11-28, owner, on the order proposed after `panel-redesign` closed: the sub-account advice's prototype, then the alert routing, then the automatic booking): "Si, dale con ese orden. Los avisos de subcuenta serían una recomendación de cómo usar la app de estrategias, que van a ir junto con otras recomendaciones y recordatorios/avisos, como por ejemplo un recordatorio para actualizar fechas de vencimiento de alertas de TradingView para usuarios con planes inferiores a premium. Como no va a ser un único aviso, conviene pensarlo como una seccion que abarque variaos aspectos que ayuden al usuario"
- L4 (2026-11-28, owner, on ex17 and on whether the Reminders, a new stored date per strategy, go in now): "Si, con los Recordatorios incluidos. Y de paso te consulto: así como unificamos los avisos de Eventos de seguridad con Notificaciones, estaría bien unificar Discepancias con Notificaciones también? Ya que ya hay un tipo de aviso que solo ve el admin, o eso tengo entendido". Checked: the admin's feed already carries the discrepancies that need the owner (`ReconciliationDiscrepancySource`, admin only), each linking to `/discrepancies`.
- L5 (2026-11-28, owner, on the MT.2 contract and on folding Discrepancies into Notifications, which the assistant advised to decide after MT.3, once the volume left is known): "Dale apruebo, y después de MT.3 decidimos si unificamos"
