# Tasks: Skipped openings

What `proposal.md` describes: a statistic of the openings a user's subscriptions did not make, in the Overview's
balance card. One branch per PR, cut from an up-to-date `main`. Runners: backend `uv run pytest`, frontend
`npm test`; strict TDD.

## Specs

The owner's words are quoted as written.

- **S1 The statistic.** L1: "al usuario le podría servir tener una estadística de la cantidad y % de operaciones
  omitidas o perdidas, ya sea por falta de capital disponible, o este tipo de superposiciones"
- **S2 Where it is drawn.** L2: "yo lo pondría dentro de la tarjeta actual de Saldo disponible, reemplazando
  Posiciones abiertas, que de todos modos se muestra inmediatamente abajo en su propia tarjeta cuando hay alguna
  posición abierta. Se pude mostrar el total de aperturas, omitidas y %. Si no entrasen todos los datos ahí sin que se
  desborde, se acotan los datos y se aclara en un tooltip que tampoco desborde"
  - The approved prototype is the spec (L4): ex1, ex2 and ex3 of
    `openspec/changes/panel-redesign/visual/project/Redesign.html`.

## Tasks

- [x] SO.0 (S2) The prototype: ex1 (the tooltip drawn open), ex2 (hidden balances) and ex3 (a phone, long figures).
  Route: inline, by the parent. Rendered with headless Edge before the owner saw it. Approved (L4).
  - The cell: "Aperturas omitidas", a dotted label; the percentage as the figure; "N de M" under it. "aperturas" was
    dropped from the sub line: on a phone "128 de 1.024 aperturas" left about 12 px of slack, "128 de 1.024" leaves
    about 70.
  - The tooltip opens leftwards from the label, with the breakdown by cause.
- [x] SO.1 (S1, S2) The contract: what counts, the migration if any, the read model, the privacy question.
  - Mapped 2026-11-30 by a read-only Sonnet explorer, spot-checked by the parent:
    - Whether a delivery opens is stored nowhere. The fan-out decides each delivery's halves (`open`, `close`,
      `close_and_open`, `fan_out_signal.py:163-209`) and puts them only in the DELIVERY_PROCESS job's payload.
    - `job_retention.py` deletes DONE jobs after 7 days, so the halves of older deliveries are gone.
    - The signal's kind can be recomputed: `PositionTransition.classify` on the signal's `position_size` and the prior
      signal's, with the same strategy and symbol (`find_prior`, `signals/infrastructure/repository.py:108`).
    - A delivery's row is terminal-latched: once PROCESSED or REJECTED, it stays so. An opening that fills is
      PROCESSED; a refused one is REJECTED with its code. A reverse's refused opening lands on the same row, because
      its close does not write PROCESSED.
    - A delivery reaches its pool through `subscriptions.pool_id` and `capital_pools`. The only index is
      `ix_signal_deliveries_user_id`.
  - **Contract, approved by the owner (L6).** Route: two Sonnet writers in parallel (backend; frontend), disjoint surfaces,
    then the parent's full gates, then an independent verifier (Risk item 1, a migration that writes existing rows).
    - **What counts.** The denominator is every delivery that runs an opening (halves `open` or `close_and_open`) and is
      decided: PROCESSED or REJECTED. In-flight deliveries are left out. The numerator is the REJECTED ones. Simulated
      and live are counted together (L5). A signal that reached no subscription wrote no delivery, so it does not
      count.
    - **The causes.**
      - Capital: `NO_AVAILABILITY`, `INSUFFICIENT_AVAILABILITY`, `REQUEST_BELOW_MIN_ORDER_SIZE`,
        `PARTIAL_BELOW_MIN_ORDER_SIZE`.
      - Overlap: `SAME_SIDE_POSITION_HELD`, `OPPOSITE_POSITION_HELD`.
      - Other: every other code. That includes a reverse whose close was refused, because its opening never ran.
    - **Migration 0052.** It adds `signal_deliveries.opens` (boolean, NOT NULL after the backfill). The fan-out writes it
      from the halves it already decides. The backfill:
      1. From the job's `halves` where the job still exists.
      2. Otherwise from the signal's kind, recomputed in SQL with the prior signal of the same strategy and symbol (the
         order `find_prior` uses). An opening is `true`, a close is `false`. A reverse is `true` unless the
         subscription had started leaving before the signal arrived; that one got the close only. This reverse case is
         an approximation, the one place the history is not exact.
      - It is rehearsed on a throwaway database restored from a fresh backup before production migrates.
    - **The read.** A use case in the signals module counts per pool, for the whole history. It is exposed as a per-pool
      route beside the pool's performance one: the same path parameters, a 404 for a pool that is not the caller's. The
      answer is `{total, skipped, capital, overlap, other}`.
      - Settled at hand-off: `GET /api/openings/pools/{exchange}/{venue}/{ccy}`, from a new router in
        `signals/infrastructure/`, behind the same sign-in as the performance routes.
    - **The panel (ex1).** The fourth cell of the balance card becomes "Aperturas omitidas" / "Skipped openings":
      - the percentage, with one decimal;
      - "N de M" under it;
      - the dotted label, whose tooltip opens below and leftwards (the existing `below` placement, which already lines the tip up with the label's right edge; a `below-end` alias was dropped at build). It names the totals
        and the three causes, and ends with "Cuenta las aperturas en simulación y en real."
      - With no openings yet, the figure is "—", the sub line "0 de 0", and the tooltip says that no opening has
        reached the subscriptions in this pool yet.
      - The eye leaves the cell as it is. The Open positions card below does not change.
    - **Privacy.** The policy's "What the app stores" lists orders and their results, but not the signals the
      subscriptions receive nor what became of them. These are already stored and shown one by one in Notifications.
      This statistic shows them in a new way. So the policy gains an item for them, in both locales: "Every signal your
      subscriptions receive and what became of it: the position it opened or closed, or why it was not done. The
      Overview counts the openings that were not done; only you see it." The version becomes `2026-11-30-draft-9`, and
      every user accepts it again.
- [x] SO.2 (S1, S2) The statistic in the panel, as the approved ex1, built to SO.1's contract.
  - Built 2026-11-30 by two Sonnet writers in parallel (backend; frontend), disjoint surfaces. Commits: `6a6593c6`
    (migration 0052 and the fan-out writing `opens`), `b91abb56` (the count, its route, privacy `2026-11-30-draft-9`),
    `41c51834` (the cell and the policy item).
  - The parent's gates: ruff and `mypy src` (442 files) clean; `npm run lint` clean; frontend 191 files, 4549 tests
    passed. The backend suite failed only in the route-guard tests, which list every route scoped to the signed-in
    user: the new route was added there and to the cross-user sweep's probes (a 404 on a pool only A holds, a 200 on
    B's own).
  - Compared with the prototype through the fixture server and headless Edge: ex1's cell and open tooltip, and the
    cell at the narrowest width headless Edge draws (about 490 px), with "12,5%" and "128 de 1.024". The figure has
    the other three's font and size. The new privacy version sent the local dev user back to the acceptance page, as
    it should.
  - Independent Sonnet verifier: every spec and contract bullet PASS. One blocker, the missing cross-user probe, fixed
    as above. Advisories: the contract's `below-end` name (text corrected), the `left_at` tie (the accepted
    approximation), and the rehearsal still to run.
- [x] SO.3 Rehearse migration 0052 on a throwaway database restored from a fresh production backup, timing it; then
  deliver (merge, migrate, deploy the panel) and record it here.
  - PR #175 merged 2026-12-01 with a merge commit, `e9389aea4e4c`.
  - Rehearsed 2026-12-01 by the owner (`rehearse_0052.sh`) on a copy restored from a fresh backup. Production held 103
    deliveries (86 decided) and 6 `delivery.process` jobs.
    - Before the upgrade, for the 6 deliveries whose job still existed, the kind pass agreed with the job's halves:
      `open -> kind true: 3`, `close -> kind false: 3`.
    - The upgrade took 639 ms. The column read `boolean, NOT NULL, no default`. Every other value of every table was
      unchanged (row fingerprints), and no delivery's value differed from its job's halves.
    - `opens`: 52 true, 51 false. Over every pool: 43 decided openings, 8 skipped.
    - Downgrade to 0051 and upgrade again: both shapes reached, existing rows the same each time. Copy dropped.
  - Deployed 2026-12-01 at 14:28 UTC by the owner (`deploy_e9389aea4e4c.sh`): a fresh backup, then 0051 to 0052 with
    the same counts as the rehearsal; both services restarted and active; the panel bundle `e9389aea4e4c` published
    (pps.6). Afterwards the panel answered 200, `/api/notifications` and the openings route 401 without identity, and
    no ERROR, CRITICAL or Traceback line was logged since the restart. The privacy version is now
    `2026-11-30-draft-9`, so every user accepts the policy again.
  - Seen, not acted on: 9 opening deliveries are neither PROCESSED nor REJECTED, while only 6 jobs are kept. The
    statistic leaves them out by contract (in flight); whether they are stuck is a separate question.
  - Looked at 2026-12-01 with two read-only queries the owner ran: nothing is stuck now. All 17 undecided
    deliveries (9 opening) come from signals of 2026-09-20 to 2026-09-29, on seats now ENDED, with no job pending.
    - 4 match the 4 `signal.process` jobs that exhausted their 5 attempts on 2026-09-20 to 2026-09-23. An exhausted
      job now ends its delivery REJECTED `JOB_FAILED` (`exhausted_job_recorder.py`); then it did not.
    - The other 13 have no job left: it ended without writing an outcome and was purged after 7 days. Two of them
      are simulated openings that filled.
    - No delivery after 2026-09-29 is undecided. Signals left ACCEPTED (17 in September, 4 in October, 45 in
      November) are expected: since C.7 the outcome is written on the delivery, and the signal's own columns hold
      only strategy-level refusals.
    - Left as they are (L8): changing them would rewrite stored history to move the statistic from 8 of 43 to at
      most 15 of 52.
- [x] SO.4 (S1) A share too small for the pool's minimum order is its own cause, apart from the lack of capital (L7).
  - `REQUEST_BELOW_MIN_ORDER_SIZE` is decided from the subscription's share of the pool's TOTAL
    (`decision.py` rule 1), before availability is read: it says nothing about other strategies. The other three
    capital codes are about what is available now.
  - The prototype: ex1's tooltip gains "Porcentaje por debajo de la orden mínima: N" after the lack of capital, and
    the lack of capital no longer counts it. It still counts as skipped, in the percentage and the total. No
    migration: the route's answer gains one count. Rendered with headless Edge, then approved (L9).
  - The count is `below_minimum` in the route's answer; `capital` no longer includes it.
  - Route: inline, by the parent. RED on assertions in the use case, the router, the client's shape check and the
    tooltip, then GREEN. A body without `below_minimum` reads as an error, as one without any other count does.
  - The Spanish line is joined to its number by a no-break space: rendered with long figures, "mínima:" and its
    number had split across two lines.
  - Gate: `ruff check` and `mypy src` clean; backend `pytest` exit 0; frontend `npm run lint` clean and `npm test`
    green. Rendered on the fixture panel and compared with the approved ex1 tooltip.
  - PR #177 merged 2026-12-01 with a merge commit, `3c52b667780c`.
  - Deployed 2026-12-01 at 16:12 UTC by the owner (`deploy_3c52b667780c.sh`), no migration: checkout
    `3c52b667780c`; both services restarted and active; the panel bundle `3c52b667780c` published (pps.6), archive
    SHA-256 `2695ef53fb7cebf2da50c321bee64ffc8ac60944381477eb8d5b8a2793f1988b`. Afterwards the panel answered 200
    and served `build.txt` `3c52b667780c`, the openings route answered 401 without identity, and no ERROR, CRITICAL or
    Traceback line was logged since the restart.

## Log

- L1 (2026-11-29, owner, `manual-trading` L14): "al usuario le podría servir tener una estadística de la cantidad y %
  de operaciones omitidas o perdidas, ya sea por falta de capital disponible, o este tipo de superposiciones"
- L2 (2026-11-30, owner): "Actualmente, se pueden rechazar aperturas en modo simulación? Con respecto a dónde
  mostrarlo, yo lo pondría dentro de la tarjeta actual de Saldo disponible, reemplazando Posiciones abiertas, que de
  todos modos se muestra inmediatamente abajo en su propia tarjeta cuando hay alguna posición abierta. Se pude mostrar
  el total de aperturas, omitidas y %. Si no entrasen todos los datos ahí sin que se desborde, se acotan los datos y se
  aclara en un tooltip que tampoco desborde"
  - Answered: yes. Simulation refuses openings for capital (it reads the real pool balance minus the simulated
    reservations, `allocate_capital.py:420`), a suspension, a pair not allowed, an archived strategy and the holding
    guards. Only LIVE refuses for the key, the leverage cap and the MT.4/MT.6 overlap.
- L3 (2026-11-30, owner, on drawing the prototype that way): "Sí, armá el prototipo así"
- L4 (2026-11-30, owner, on ex1 to ex3): "Apruebo"
- L5 (2026-11-30, owner, on whether simulated openings count; the assistant recommended counting both modes, since a
  rejected delivery records no mode): "Sí, contemos los dos modos juntos y se aclara en el tooltip o donde corresponda
  y quede mejor"
  - Placed in the tooltip, as its last line: "Cuenta las aperturas en simulación y en real." Nothing else in the cell
    changes.
- L6 (2026-11-30, owner, on SO.1's contract): "Sí, apruebo el contrato"
- L7 (2026-12-01, owner): "Conviene diferenciar entre aperturas omitidas por falta de capital porque otras estrategias
  lo estan usando, o porque el share del pool es muy chico para abrir posición? Creo recordar que varias de las
  omitidas en mi caso fueron por tener un % muy chico de share para estrategias de test y se prevenía abrir la
  posición. Pero no estoy seguro si se debería contar esa situación. Que opinas?"
  - The assistant recommended counting it as skipped, as a cause of its own. The owner: "Sí, contala como causa
    aparte y armá el prototipo."
- L8 (2026-12-01, owner, on the 17 undecided deliveries of September; the assistant recommended leaving them): "Lo
  que me recomiendes."
- L9 (2026-12-01, owner, on SO.4's prototype, ex1's tooltip with "Porcentaje por debajo de la orden mínima: 1"):
  "Apruebo el prototipo"
