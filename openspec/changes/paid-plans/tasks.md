# Tasks: Paid plans

What `proposal.md` describes: a margin of free Access seats and their survey on `/users`, three plans limiting what is
active, a grace period when a plan lapses, and payment in USDT verified on-chain into a balance that does not refund.
One branch per PR, cut from an up-to-date `main`. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

- **S1 The seat margin.** At least 2 Access seats are kept free (a setting). Free users' seats are freed before
  paying ones', the oldest sign-in first.
- **S2 The seat survey.** `/users` shows the seats taken out of 50, the margin, how many are held by each plan, and on
  each row the user's plan and whether they hold a seat.
- **S3 The plans.** Free: 2 own strategies and 2 subscriptions to other authors' (D5). Pro: 10 and 10. Premium: 25
  and 25. A strategy's author trades it through their own subscription, which does not count. The admin has no
  limit. Each plan's two limits are settings, so they change without a release (D5).
- **S4 The limit is on what is active.** A strategy or subscription beyond the plan is out of plan: it opens nothing
  new, its closes keep running (as public-site LS9), and it cannot be made active again while the plan does not allow
  it. Freezing what a lapsed plan had was rejected: one payment would buy a strategy that runs for years.
- **S5 The grace period.** A plan runs until a date; a payment extends it from that date, so paying late gains
  nothing. After the date, 7 days of grace, with a notice when it starts and a day before it ends.
- **S6 What stays active by default.** If the user chose nothing when the grace ends, the oldest stay active,
  strategies and subscriptions alike, up to the plan's limit (on Free, the two oldest of each).
- **S7 Payment in USDT, verified on-chain.** On TRON (TRC20) and BNB Chain (BEP20), both offered, since which is
  cheaper changes over time. The system verifies a payment; the admin never approves one by hand. Each user's own
  deposit address, not a hash the user types nor a tagged amount, ties a transfer to its user (D16).
- **S8 A balance that does not refund.** Every payment is credited, a short one included; a plan is drawn from the
  balance, and what is left carries over. An underpayment waits for the next payment, since an exchange's minimum
  withdrawal rules out sending the difference.
- **S9 The guide.** It explains choosing the network, copying the exact address, checking the amount that arrives
  (exchanges show it before confirming), and what happens if less arrives.

## Tasks

The order is a first cut; each task is planned when it starts.

- [x] PP.0 (S2) The prototype of the seat survey on `/users`: ex22 of
  `openspec/changes/panel-redesign/visual/project/Redesign.html`. Route: inline, by the parent. Rendered with headless
  Edge before the owner saw it, and the table's fit measured at a 1500 px window: 37 px to spare with a capped long
  name, against 106 for ex16. Approved 2026-12-01 (D3).
- [x] PP.1 (S1) The seat margin: a worker job and the Access seat adapter. Route: inline, by the parent (one unit,
  no writer reason). Risk: item 2 (a new API token, and a write to Cloudflare that frees users' seats), so an
  independent verifier runs after the gate. Plan:
  - `identity/domain/access_seats.py`: which seats to free, a pure rule (D4).
  - `identity/application/seat_margin_handler.py`: the recurring `access.seat_margin` job; it reads the seats, frees
    what the rule picks and enqueues its successor only after both calls succeed.
  - `identity/infrastructure/cloudflare_access_seats.py`: the adapter over `GET /accounts/{id}/access/users` and
    `PATCH /accounts/{id}/access/seats`, refusing any answer it cannot read rather than guessing a count.
  - Settings: `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` (a secret, never logged), the seat limit (50), the
    margin (2) and the interval. With no token or account the job frees nothing and says so in the log.
  - The privacy policy already says Cloudflare sees each user's e-mail and when they sign in; this job stores and
    shows nothing new, so the policy and its version stay as they are.

  Done: RED seen on an assertion for the rule, the handler and the adapter; the guards proven by mutation. The
  independent verifier found no blocker. Of its two advisories, one was fixed: Cloudflare answering `success: true`
  proves nothing by itself, so the job reads the seats again after a free and logs an error, which reaches the
  alerts, for any it asked to free that is still held. The other stays: the token is a plain `str` setting, like
  every other secret in `Settings`, and nothing logs the settings.

  Delivered: PR #183, merged as `aea73be3` and deployed on 2026-12-02 (backend only, no panel build). The token is a
  user token holding the two permissions, restricted to the VPS's addresses. Its first runs were refused with HTTP
  401 (`10000 Authentication error`): the filter held only the IPv4 address, and the worker reaches Cloudflare over
  IPv6. A read-only check from the VPS showed the listing answered 200 over IPv4 and 401 over IPv6; adding the VPS's
  IPv6 /64 to the filter fixed it with no restart. First run after that: 4 of 50 seats held, none freed.
- [x] PP.2 (S2) The seat survey on `/users`, as the approved PP.0, and assigning a plan from the same table, as the
  approved ex23 (D7). Plan, in units:
  - The backend (a writer, in parallel with the next). Migration 0055 stores the survey (D8); the seat margin job
    writes it on every run and frees Free users' seats before paying users', the admin's last (D4: PP.1 ordered by
    sign-in alone). `GET /api/admin/users` gains each user's `seat`; `GET /api/admin/users/seats` answers the
    strip: seats held out of the limit, by plan in force, the margin, and how many users hold none. Risk: item 1 (a
    migration), rehearsed before production migrates.
  - The panel (a writer): the Users page as ex22 (the strip, the Plan column, the mode as a dot before Positions,
    Identity capped at 140 px) and the plan panel as ex23, against the contract above.
  - The privacy policy and its version, inline by the parent at the end, since both locale files are the panel
    writer's until then.

  Built (both writers, then the parent):
  - Storage: `user_seats` (one row per user: held, last sign-in, `lost_at` and `lost_reason` together, observed)
    and `seat_surveys` (a single row: when, how many held). A seat whose e-mail matches no user counts in the total
    and is stored for no one. Deleting an account deletes its seat row, since the last sign-in is about someone the
    row no longer names.
  - The job records what its last read found: after a free it reads again, so a free Cloudflare ignored is
    recorded as still held. A failed read, or no Cloudflare settings, records nothing.
  - The panel sends an end date as the last second of that day in UTC, so a plan "until Dec 14" runs through the
    day the table shows; its start would end it the evening before in Argentina.
  - Free's limits in the "back to Free" sentence come from the server: `GET /admin/users/seats` carries
    `free_limits`, read from the settings the limits are enforced with. A copy kept in the panel would fall behind
    a changed setting without anything saying so. If the seats cannot be read, the sentence names no numbers.
  - Save is an outline in the gain colour, not ex23's filled button: every green button in the app is one (L26).

  Verification: the full gates green (backend in three batches and again in its real order; frontend 4621 tests).
  The independent verifier found no blocker: migration 0055 round-trips on a throwaway database with the `users`
  rows unchanged, and every named check refuses its bad row. Advisories, accepted:
  - A seat whose e-mail matches no user (an e-mail changed at Cloudflare's side, say) counts under Free and is
    stored for no one, with no log line: the strip shows a seat the table cannot place.
  - A user created after the last survey reads `seat: null` and is not counted among those without a seat until
    the next run, at most the job's interval later.
  - Not this change: `test_open_positions_read_only.py` expects a vault with no credential, and fails when the
    suite is run in batches that put `accounts` or `execution` right before `performance`. It passes in the real
    order, where a folder in between cleans them up. The test depends on order; worth isolating some day.

  Delivered: PR #189, merged as `8ddd6d56eb23`.
  - Rehearsed on 2026-12-03 on a copy restored from a fresh backup (4 active users, none deleted). The upgrade took
    656 ms and created both tables with their 8 named constraints, empty; every existing row was unchanged, also
    after a downgrade and upgrade again. Copy dropped.
  - Deployed on 2026-12-03 at 15:30 UTC: a fresh backup, 0054 to 0055, both services restarted and active, and the
    panel bundle `8ddd6d56eb23` published (pps.6). Afterwards the panel answered 200, the seats route 401 without
    identity, and no ERROR, CRITICAL or Traceback line was logged since the restart. No survey was stored yet: the
    margin job writes the first one on its next run. It did, within minutes, and the strip showed on `/users`.
  - The "Until" field is the native date input, as the alert expiry's is, not ex23's formatted text.
  - Privacy version `2026-12-02-draft-11`: a `seat` item after the plan, and the administrator's sentence names
    the access seat.
- [x] PP.3 (S3, S4) Plans and their limits on what is active. Route: inline, by the parent. Two PRs, in order:
  - [x] PP.3a The plan of a user. `users.plan` (`FREE` by default) and `users.plan_until`; a plan whose date has
    passed counts as Free (PP.4 adds the grace). The admin assigns a plan with an end date
    (`PUT /admin/users/{id}/plan`), recorded in `plan_assignments`, and `/admin/users` reads the plan. The six limits
    are settings. The privacy policy names the plan and the record, and its version is bumped. Risk: item 1 (a
    migration on `users`), rehearsed on a restored backup before production migrates.

    Built: RED seen on an assertion for the migration, the plan rule, the endpoint, the limits and the policy; the
    deleted-user filter proven by mutation. Backend and frontend gates green. The independent verifier found no
    blocker. Its advisories: a deleted account keeps its plan and its records, which PP.3b and PP.4 must skip; the
    record also keeps which admin assigned a plan, which says nothing about the user; a successful assignment logs
    nothing, the record being its trace.

    Delivered: PR #185, merged as `a07fe8a5703d`.
    - Rehearsed on 2026-12-02 on a copy restored from a fresh backup (4 users, none deleted). The upgrade took
      596 ms; every existing row was unchanged; all 4 users on Free, no date, no assignment, the 4 checks present.
      Downgrade and upgrade again left the rows unchanged. Copy dropped.
    - Deployed on 2026-12-02 at 04:23 UTC: a fresh backup, then 0052 to 0053 with the rehearsal's counts; both
      services restarted and active; the panel bundle `a07fe8a5703d` published (pps.6). Afterwards the panel answered
      200, `GET /api/admin/users` and the plan route 401 without identity, and no ERROR, CRITICAL or Traceback line
      was logged since the restart. The privacy version is now `2026-12-02-draft-10`, so every user accepts the
      policy again.
  - [x] PP.3b The limits. Enabling an own strategy, or subscribing to another author's, beyond the plan is refused at
    the door. "Out of plan" is computed, never stored: an author's active strategies and a user's active subscriptions
    to others are ranked by creation, and the ones past the limit open nothing on a signal while their closes keep
    running, checked where the author suspension is (LS9) and again inside the pool lock, with a safety event the
    subscriber is notified by. A user picks what stays in plan by disabling a strategy or leaving a subscription. The
    admin has no limit. Risk: item 4 (a check inside the pool lock). The admin's screen to assign a plan goes with
    PP.2, after its prototype.

    Plan, in units:
    - Core, inline by the parent: `identity/infrastructure/plan_standing.py` reads the limits in force (none for the
      admin), counts what is active and says whether a strategy or a subscription ranks past the limit. Plain reads.
    - The door (a writer, in parallel with the next): enabling a strategy (`PATCH /api/strategies/{id}`) or
      subscribing (`POST /api/subscriptions`, links and codes included) beyond the limit answers 409
      `PLAN_LIMIT_REACHED`, counted with the user's row locked so two concurrent requests cannot both pass.
    - The signal path (a writer): out of plan is refused before the lock, where the author suspension is, and again
      in it. Two safety event kinds, `OPENING_REFUSED_STRATEGY_OUT_OF_PLAN` (the author's plan) and
      `OPENING_REFUSED_SUBSCRIPTION_OUT_OF_PLAN` (the subscriber's), each with its own text; migration 0054 widens
      `ck_safety_events_kind`, rehearsed before production migrates. Both reach Notifications as refusals.
    - The panel, inline by the parent: the refusal in the enable dialog and the subscribe panel, and the two
      notification sentences, in both locales.
    - Nothing new is stored about a user, so the privacy policy stays as it is.

    Built: the core and the panel inline; the door and the signal path by two writers in parallel, each diff inside
    its declared surface. RED seen on an assertion for every refusing rule; the tests that guard against refusing
    too much (the admin, an update that leaves `enabled` alone) proven by mutation; the composition test turns red
    when the policy wrap or the admin's e-mail is broken. The door locks the user row before the strategy row, as
    `SuspendAccount` does, and the concurrency tests show the second request waiting, then refused. Backend and
    frontend gates green. The independent verifier found no blocker. Its advisories: `AllocateCapital`'s
    `delivery_plan` and the snapshot's flag default to "in plan", so a composition that forgets them fails
    silently (only `main`'s does, and the composition test pins it); fan-out reads the unwrapped policy, which is
    harmless since it decides no opening.

    Delivered: PR #187, merged as `d39cd204ee5a`.
    - Rehearsed on 2026-12-02 on a copy restored from a fresh backup (3 safety events). The upgrade took 588 ms; the
      kind check gained the two kinds; every existing row was unchanged, also after a downgrade and upgrade again.
      Copy dropped. A read-only survey beside it: every user on Free, the admin's e-mail matching one user row, the
      admin with 4 active strategies, and no user on Free over either limit.
    - Deployed on 2026-12-02 at 16:12 UTC. Before anything changed, the new code itself found none of the 4 active
      strategies and 4 active subscriptions out of plan. Then a fresh backup, 0053 to 0054, both services restarted
      and active, and the panel bundle `d39cd204ee5a` published (pps.6). Afterwards the panel answered 200, the
      subscribe route 401 without identity, and no ERROR, CRITICAL or Traceback line was logged since the restart.
  A survey of production on 2026-12-02 found no user other than the admin with an active strategy or subscription,
  so deploying the limits stops nothing that runs today.
- [x] PP.4 (S4, S5, S6) A plan that lapses: the grace period, out of plan, the default choice, the notices. As the
  approved ex24 (D9). Plan, in two units built in parallel against one contract, then the parent:
  - The backend (a writer). The grace is one rule: `effective_plan` keeps a paid plan in force until 7 days after
    its date, so the door, the signal path and the seat survey all follow it. Migration 0056 stores a user's choice
    of what stays active, made for the plan date in force: renewing changes the date, so a choice made before is not
    used. Out of plan ranks the chosen first, then the oldest, as today; once the grace is over, what the choice
    left out is out of plan even with room under the limit (D11). `GET /api/me/plan` tells the user their
    plan, its grace and, during the grace, what is active and what would stay; `PUT /api/me/plan/choice` saves the
    choice, only during the grace and never past the limits of the plan it falls back to. Two notices are read, not
    stored, as the alert expiry's are: when the grace starts and a day before it ends. The authored strategies and
    the held subscriptions say whether each is out of plan, so a subscriber sees it as a suspended author's strategy
    is seen. `/admin/users` gains the plan in force and the grace's end, so the panel copies no rule. Risk: item 1
    (a migration), rehearsed before production migrates.
  - The panel (a writer): the amber notice over My strategies and My subscriptions, the choice dialog, the grey
    notice once chosen, "Out of plan" on rows, the two notices in Notifications, and the Users table reading the
    plan in force from the server.
  - The choice stores something new about each user, what they keep and when they chose, which the policy's "your
    settings" does not name, so the policy gains a line for it and its version is bumped, as D8's seat survey did.

  Built: the backend and the panel by two writers in parallel against one contract, each diff inside its surface;
  then the parent. RED seen on an assertion for every new rule; the guards that passed at once (the grace boundary
  of the left-out items, a choice for another date, the `kept` column's default, the last-day wording of the
  notice) proven by mutation. The "ends tomorrow" wording, in the notice and in Notifications, starts at 00:00 UTC
  of the day before the grace's last day: a plan date is the last second of its day, so "a day before the end"
  would have fallen at the very end of that day. The strategy delete history check counts the new reference to a
  strategy under its enablement events: only an active strategy can be chosen, and the item cascades with it.
  Backend and frontend gates green. The independent verifier found no blocker; its two findings, an empty choice
  that kept two strategies opening and the policy not naming the choice, became D11 and the policy line, and its
  recheck passed both. Its advisories: the grace notices stay in Notifications after the grace until a renewal or
  a move to Free; "stops opening on" is the grace's end plus a day, right for dates at the last second of a day,
  which is the only kind the admin can assign.

  Delivered: PR #191, merged as `0ac57e6fc9d8`.
  - Rehearsed on 2026-12-03 on a copy restored from a fresh backup (4 users, all on Free, so the grace changes no
    plan in force). The upgrade took 645 ms and created both tables with their 9 named constraints, `kept` not
    null and true by default; every existing row was unchanged, also after a downgrade and upgrade again. Copy
    dropped.
  - Deployed on 2026-12-03 at 20:07 UTC: a fresh backup, 0055 to 0056, then the new code's own verdict found none
    of the 4 active strategies and 4 active subscriptions out of plan; both services restarted and active, and the
    panel bundle `0ac57e6fc9d8` published (pps.6). Afterwards the panel answered 200, `/api/me/plan` 401 without
    identity, and no ERROR, CRITICAL or Traceback line was logged since the restart.
  - The first run of the deploy script stopped before changing anything: its pre-change check ran the new code,
    which reads the tables 0056 creates. The check now runs after the migration and before the restart, when the
    running code does not read those tables yet, and undoes the migration if anything would be out of plan.
  - The deploy scripts now refuse only in the 5 minutes before and the 5 after a 4h candle close, not 10 and 10:
    a deploy takes a couple of minutes, and a restart in the minutes after the close would lose a webhook for good,
    since TradingView does not retry.
- [x] PP.5 (S7, S8) Charges, the network adapters, the balance. The grace notice gains a way to renew (D10).
  First the prototype of the Plan view, ex25 of `openspec/changes/panel-redesign/visual/project/Redesign.html`
  (D13-D17). Route: inline, by the parent. Rendered with headless Edge before the owner saw it. Approved 2026-12-04
  (D18). The rest is delivered as six units, one PR each, in order; users see nothing until PP.5e ships the view:
  - [x] PP.5a (S8) The balance and the prices, by the rules of D20: a `billing` module with its ledger, the
    purchase, moving up, the armed purchase, the renewal settings and the credit of a payment; the API the Plan view
    reads; migration 0057; the privacy policy, covering everything PP.5 stores, with its version bumped. Route: one
    writer on Sonnet (context backstop: the parent session is long). Risk: item 1 (it moves users' plan dates and
    money), so an independent verifier runs after the gate.
    - The writer added an append-only trigger on the ledger (UPDATE and DELETE refused), a `seq` column that orders
      rows written in the same instant, and a sign-up gate on paying, moving up and the renewal; cancelling an armed
      purchase is not gated. Refusals answer 409 with `{"detail": {"error": CODE}}`, as the plan routes do.
    - The gate found that the unit's tests left users with a plan in the shared test database, and that a PP.4 test
      left the owner on Pro until 2026-12-10, which failed the out-of-plan tests in the full suite until a week
      after that date. Both now clean up.
    - The independent verifier probed every rule on real PostgreSQL. One blocker: a move up converted at the period
      of the last purchase even when the admin had assigned the plan after it; it now converts at a month then, as
      D20 says, pinned by a regression test. At D12's prices the two ratios are equal, so it showed only with other
      prices. The privacy policy said no payment details are stored; it now names card and bank account details.
    - Its advisories, for the units that follow:
      - Crediting a soft-deleted user is refused, so PP.5c must still record the payment (S8).
      - The admin's assignment leaves a stored move down in place, so PP.5d buys it only while it is lower than the
        plan in force.
      - An armed purchase refused when a payment arrives stays armed, showing nothing missing, until the next
        payment.
      - A second "Pay" right after a purchase arms another one, which the next payment buys; PP.5e confirms before
        arming while a plan was just bought.
      - A purchase racing the user's own account deletion can still draw the balance: the account lock checks the
        user row without locking it.

    Delivered: PR #197, merged as `a28e516e80d7`.
    - Rehearsed on 2026-12-05 on a copy restored from a fresh backup (4 active users, none deleted). The upgrade took
      604 ms and created both tables with their 19 named constraints and the append-only trigger, empty; every
      existing row was unchanged. On the copy, a probe payment was inserted, and an UPDATE, a DELETE and a second
      credit of the same transaction were each refused. A downgrade and an upgrade again left the existing rows
      unchanged. Copy dropped.
    - Deployed on 2026-12-05 at 14:04 UTC: a fresh backup, 0056 to 0057 with the rehearsal's counts and no billing
      row stored, both services restarted and active, and the panel bundle `a28e516e80d7` published (pps.6).
      Afterwards the panel answered 200, `GET /api/me/billing` 401 without identity, and no ERROR, CRITICAL or
      Traceback line was logged since the restart. The privacy version is now `2026-12-04-draft-13`, so every user
      accepts the policy again.
  - [x] PP.5b (S7) The deposit addresses (D16, D19): BIP32 public derivation from one extended public key per
    network, TRON and BNB Chain addresses, the next index assigned the first time a user pays; and a script the owner
    runs at home that derives the extended keys from the seed and prints the first addresses. Risk: item 1 (a wrong
    address loses what is sent to it, for good), so before any user sees an address the owner compares the first
    ones with their own wallet. Built by the rules of D21. Route: one writer on Sonnet (context backstop: the parent
    session is long); the parent runs the full gate, then an independent verifier, since the risk is item 1.
    - Domain, no framework: secp256k1 on public points only (decompression, addition, multiplication of the
      generator), BIP32 public child derivation, the `xpub` encoding with its Base58Check, Keccak-256 from
      `pycryptodome`, a TRON address (Base58Check of `0x41` and the last 20 bytes of the hash) and a BNB Chain address
      (`0x` and the same 20 bytes, EIP-55 mixed case). Pinned by BIP32's published vectors and by addresses known
      for BIP39's published mnemonic, cross-checked once against an independent library in a scratch environment.
    - Migration 0058, `deposit_addresses`: user, network, index, address; unique per user and network, per network
      and index, and per network and address. A user's address is never changed or deleted.
    - `POST /api/me/billing/deposit-address {network}` returns the user's address on that network, assigning the
      next index the first time, under a per-network lock so two users never get the same index. It requires a
      complete profile. A network with no extended key configured is refused (`NETWORK_NOT_CONFIGURED`), and an
      extended key that does not parse is logged as an error. `GET /api/me/billing` lists the addresses assigned.
    - `scripts/derive_deposit_keys.py`, run by the owner at home: the BIP39 mnemonic typed without echo, BIP32
      private derivation to each network's account, and prints each account's `xpub` and its first addresses. It
      stores nothing and writes no file.
    - `scripts/print_deposit_addresses.py`, run on the server: prints the first addresses of each configured
      extended key, which the owner compares with their wallet before any user sees one.

    Built: RED seen on an assertion for the derivation, the migration, the use case, the route and both scripts; the
    lock, the re-read under it, the hardened-index guard, the checksum, EIP-55 and the gate proven by mutation.
    `pycryptodome` also gives RIPEMD-160 for a key's fingerprint, since `hashlib` may lack it under OpenSSL 3. The
    address rows are guarded like the ledger: a trigger refuses UPDATE and DELETE. A user's address is still given
    after its network's key is unset. Backend gate green.
    - The independent verifier compared the code with two independent libraries over four seeds (BIP39's published
      mnemonic with and without a passphrase, and two random ones, one with a non-ASCII passphrase), at indexes 0 to
      9, 1000, 65535 and 2^31-1: 116 values, all equal. It found no blocker. Twelve users asking at once got indexes
      0 to 11, and one user asking several times at once got one address. Every malformed key was refused, and no
      body answered 500.
    - Its advisories: a key of any depth parses, so a key exported at the wrong level gives addresses that look
      valid but are not the account's, which the comparison with the wallet catches; an extra body field is ignored,
      as on the other routes; the mnemonic's checksum is not validated, as the script says.

    Delivered: PR #199, merged as `445158503151`.
    - Rehearsed on 2026-12-05 on a copy restored from a fresh backup (4 active users, none deleted). The upgrade took
      597 ms and created the table with its 7 named constraints and its guard trigger, empty; every existing row was
      unchanged. On the copy, a probe address was inserted, and an UPDATE, a DELETE and a second address at the same
      index were each refused. A downgrade and an upgrade again left the existing rows unchanged. Copy dropped.
    - Deployed on 2026-12-05 at 16:11 UTC: a fresh backup, 0057 to 0058 with the rehearsal's counts and no address
      stored, both services restarted and active. The frontend did not change, so the panel bundle stays
      `a28e516e80d7`. Afterwards the panel answered 200, `GET /api/me/billing` and the deposit-address route 401
      without identity, and no ERROR, CRITICAL or Traceback line was logged since the restart.
    - Pending, before PP.5e shows any address: the owner derives the two extended keys at home with
      `derive_deposit_keys.py`, sets `DEPOSIT_XPUB_TRON` and `DEPOSIT_XPUB_BSC` on the server, restarts the API, and
      compares what `print_deposit_addresses.py` prints there with their own wallet. Until then the route answers
      `NETWORK_NOT_CONFIGURED`.
  - [x] PP.5c (S7, S8) Reading payments: a recurring job reads the USDT transfers to each address through each
    network's public explorer API (D2), waits for confirmations, credits each transfer once, and makes the armed
    purchase; the notices of a payment received, short, or with no purchase pending. The explorers' current terms are
    checked first: BNB Chain's may need a key. Risk: items 1 and 4. Built by the rules of D22. Route: one writer on
    Sonnet (context backstop: the parent session is long); the parent runs the full gates, then an independent
    verifier.
    - A recurring job, `DEPOSIT_SCAN`, seeded and watched like the other chains. Each run reads both networks; a
      network whose reader fails is logged and retried on the next run, and the other network goes on.
    - TRON, through TronGrid: for each assigned TRON address, its confirmed incoming TRC20 transfers of the USDT
      contract (`TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t`, 6 decimals). Only `Transfer` records count: the endpoint also
      lists approvals.
    - BNB Chain, through NodeReal: one `eth_getLogs` per block range, over the USDT contract
      (`0x55d398326f99059fF775485246999027B3197955`, 18 decimals), the `Transfer` topic and every assigned address
      as recipient, up to the `finalized` block. The last block read is stored per network (migration 0059), and
      ranges are read in bounded chunks.
    - A transfer is identified by its transaction and its place in it: `<hash>:<log index>` on BNB Chain and
      `<transaction id>:<recipient>` on TRON, so one transaction paying two users credits both. The existing unique
      `(network, tx_id)` credits each once.
    - Every transfer above zero is credited through `CreditPayment`, which makes the armed purchase when the balance
      covers it. A transfer to a deleted user's address is still recorded in the ledger (S8), and buys nothing.
    - The notices, as ex25 shows them: a payment received (and what it bought), a payment short of the armed
      purchase (what is missing), and a payment with no purchase pending (it stays in the balance). They are read
      from the ledger, like the other notices, in both locales.
    - `scripts/check_deposit_readers.py`, run on the server once the keys are set: reads one known public address on
      each network and prints what each reader understood (counts, amounts, confirmations), so the payload shapes are
      confirmed against the live services before a user pays.

    Built: RED seen on an assertion for the settings, the migration, the amounts, the deleted-user credit, the scan,
    both readers, the handler, the wiring, the script and the notices; the type, token and `removed` filters, the
    rollback, the cursor saved after the credits, the address normalization and the deleted-account filter proven by
    mutation. Backend and frontend gates green. TronGrid's payload shape was confirmed by one unkeyed request;
    NodeReal's is the standard JSON-RPC log shape, not yet seen live.
    - A payment row keeps the plan, period and price of the purchase armed when it arrived, so its notice can tell
      a short payment from one with nothing pending after the purchase is cleared.
    - A transaction paying one TRON address twice is credited once, for the sum, as D22's identity implies. TRON
      reads at most ten pages per address per run, with a warning when it stops there.
    - The independent verifier probed the readers with crafted payloads, and the scan on real PostgreSQL: four
      concurrent scans credited each transfer once, one transaction paying two users credited both, and a credit
      failing mid-range left the cursor at the last complete chunk, from where the next run went on without a double
      credit. Neither key appeared in any log or exception. One blocker: the short notice priced the armed purchase
      at the current prices, so a later price change rewrote it, and could even turn it into "nothing pending". The
      price is now stored on the payment row, pinned by a regression test. The readers' errors also no longer carry
      the library's exception, whose message could hold NodeReal's keyed URL.
    - Its advisories:
      - A payment whose purchase was refused although the balance covered it reads "no purchase pending".
      - A BNB Chain range the provider refuses, or a USDT log that cannot be read, stops that network's scan on
        every run, with an error logged each time, until it is looked at.
      - Once a reader key is unset, payments to addresses already given on that network are not read.
      - The TRON sample was read from the contract's own history, so `only_to` was not exercised live.

    Delivered: PR #201, merged as `0961fb8f5cd0`.
    - Rehearsed on 2026-12-06 on a copy restored from a fresh backup (4 users, no billing entries). The upgrade took
      568 ms and created the cursor table with its 3 named constraints, empty, and the `armed_price` column with its
      check, set on no row; every existing row was unchanged. On the copy, a BSC cursor was stored and moved forward,
      and an unknown network, a negative block and a second cursor for one network were each refused. A downgrade and
      an upgrade again left the existing rows unchanged. Copy dropped.
    - Deployed on 2026-12-06 at 22:41 UTC: a fresh backup, 0058 to 0059 with the rehearsal's counts, both services
      restarted and active, and the panel bundle `0961fb8f5cd0` built from a clean worktree of `main` and swapped in
      (pps.6). Afterwards the panel answered 200 and served that bundle, `GET /api/me/billing` answered 401 without
      identity, the first scan logged "no network is read", and no ERROR, CRITICAL or Traceback line was logged since
      the restart.
    - The deploy script's chain check counted nothing: it asked for the kind `DEPOSIT_SCAN`, but the jobs table stores
      the value `deposit.scan`. A read-only check by the stored value then found two runs done and the next one
      pending, due within the 300 s interval.
    - Pending, before anyone pays: the owner sets `TRONGRID_API_KEY` and `NODEREAL_API_KEY` beside the two extended
      keys (PP.5b), restarts both services, and runs `check_deposit_readers.py` on the server, which settles
      NodeReal's live payload shape and its range limits. Until then the job reads no network.
    - Done on 2026-12-06. The first extended keys gave addresses that matched no wallet: the mnemonic had been
      entered again at the passphrase prompt. Derived again with no passphrase, address `0/0` of each network is the
      address the collection wallet shows, and the server prints the same. `check_deposit_readers.py` then read BNB
      Chain through NodeReal: 20000 blocks in chunks of 2000, three transfers to the default address with their
      amounts and confirmations, one of them of zero. TRON answered HTTP 429 on the default address, the USDT
      contract, whose long history was read page after page; one address of the wallet, one request, read cleanly
      with the same key. PP.5c.1 follows from that run.
  - [x] PP.5c.1 (S7, D23) What the first live run showed. Risk: item 1. Route: inline; the parent runs the gates,
    then an independent verifier.
    - A transfer from before its address was given is not credited (D23). Each transfer carries its block time:
      TRON's `block_timestamp`, and on BNB Chain the time of its block, asked once per block in a read.
    - TronGrid is asked at most two requests a second within a read, and a 429 is waited out and asked again three
      times, two, four and eight seconds apart, before that network's run fails.
    - `derive_deposit_keys.py` says at the passphrase prompt that most wallets, Trust Wallet among them, use none, and
      refuses the mnemonic given again there.
    - `check_deposit_readers.py` prints amounts without an exponent or trailing zeros, and each transfer's time.

    Built: RED seen on an assertion for the scan's rule, both readers' dating, the pacing and the 429 retry, the
    passphrase prompt and refusal, and the script's output; the grace, the refusal not to retry other statuses and
    the block asked only when a chunk has a transfer proven by mutation. Backend gate green. The independent verifier
    found every item met and no blocker: the grace held at exactly ten minutes and refused one second past it, a
    mixed batch credited only the valid transfers and still moved the cursor, a 429 on a later page was waited out,
    and the 429 error carried no key and no chained exception. Its advisory: the request interval is also waited
    before each retry, so the retries wait half a second longer than their nominal pauses.

    Delivered: PR #203, merged as `2b91c7ad03ea`.
    - Deployed on 2026-12-07 at 15:00 UTC, 180 minutes into the 4h candle: a backend restart only, with no migration
      (production and the code both at 0059) and no panel change. Both services restarted and active,
      `GET /api/me/billing` answered 401 without identity, and one deposit scan job was waiting.
    - The first scan on the new code, at 16:04:59 server time, read both networks: TRON and BSC each credited 0,
      already credited 0, ignored 0. No TronGrid 429 was left unanswered, and no ERROR, CRITICAL or Traceback line was
      logged since the restart.
  - [x] PP.5d (D14, D15, D24) The renewal: on the plan's date a job renews from the balance when the renewal is on and
    the balance covers it, applies a move down chosen for the next period, and notices a renewal done or not done.
    Risk: item 1 (it draws users' balances and moves plan dates; migration 0060 widens three checks). Route: one
    writer on Sonnet (context backstop: the parent session is long), then an independent verifier.
    - Migration 0060: `RENEWAL_NOT_DONE` joins the ledger's kinds, with an amount of zero, a plan and a period, and
      the armed-price check widened to it. Rehearsed on a copy restored from a fresh backup before production.
    - The renewal of one user, in one transaction, account lock first: it re-reads everything under the lock and
      does nothing unless the renewal is on, the plan is paid, its date has passed, its grace has not, the account
      is not deleted, and no `RENEWAL_NOT_DONE` row names that date. It buys, or records why it did not, by D24.
    - The job: a recurring kind seeded and watched like the deposit scan, with its interval as a setting. It lists
      the users to renew without locks and renews each in a transaction of its own; one user's failure is logged
      and does not stop the others. It logs one line per run with counts only.
    - The notices `PLAN_RENEWED` and `PLAN_NOT_RENEWED`, read from the automatic rows, in both locales, as ex25.
    - The privacy policy names the renewal not done among the ledger's movements, and its version is bumped.

    Built: RED seen on an assertion for the migration's checks, the renewal (every condition and both outcomes), the
    run and its counts, the handler and its log line, the wiring, both notices in both locales and the privacy text and
    version; the conditions of the renewal (on, date, grace, tried, deleted, a stored move down not lower than the
    plan, the armed purchase kept), the candidate query's filters, the sign check of the new kind, the automatic
    filter of the notice source and the date check of the panel's description proven by mutation. Backend and frontend
    focused checks green; the parent runs the full gates.
    - Where D24 was silent: the renewal commits on every path, so the account lock is released when it does nothing;
      the job's candidates and each renewal use a session of their own from the session factory, and only the
      successor rides the queue's session; the run logs a failed user at ERROR with the exception type alone, and the
      per-run line carries counts only (renewed, not done, skipped, failed); the notice reads the price from the
      `armed_price` column and never from the settings; an admin is not excluded from the notices.
    - The payment notice finds what a payment bought through the next ledger row at the same instant. The renewal's
      purchase can be that row when a payment and a renewal share an instant, so the lookup now skips an automatic
      purchase; a test pins that a payment is not told as having bought what the renewal bought.
    - Migration 0060 downgrades only while no `RENEWAL_NOT_DONE` row exists, since the ledger is append-only and the
      old kind check would orphan one; with one it refuses and says so, leaving the database at 0060.
    - The notices' titles carry no final full stop, as the payment notices' do; the sentences are ex25's, with money
      formatted as the payment notices format it (two decimals).
    - Full gates: backend ruff, mypy and pytest green. In the frontend, one test outside this change fails on `main`
      as well: a public strategy page test whose fixture's last curve point, 2026-11-05, has fallen out of the default
      range; it is fixed apart.
    - The independent verifier found every bullet and every clause of D24 met and no blocker. On real PostgreSQL it
      saw the date and grace boundaries to the second; every skip left the ledger, the accounts and the users
      unchanged by hash; a short balance recorded one row, with nothing drawn, not retried after a covering payment,
      which then bought only the armed purchase; a renewal and a manual purchase queued on the account lock with no
      double draw; and buying, arming, crediting and moving up gave the same rows as on `main`. Its advisories were
      the two notice choices above, which differ from ex25's text.

    Delivered: PR #205, merged as `6d293be05b93`.
    - Rehearsed on 2026-12-08 on a copy restored from a fresh backup (4 active users, 1 on a paid plan, no billing
      entries). The upgrade took 619 ms, left 8 checks on `billing_entries` with the 3 widened ones naming the new
      kind, and changed no stored row. A downgrade with no renewal row restored the 0059 checks exactly, and the
      upgrade ran again. On the copy, a renewal not done of zero with its price was accepted; one that draws money, one
      with a transaction and a purchase with an armed price were each refused; and with that row stored, the downgrade
      was refused and left the copy at 0060. Copy dropped.
    - Deployed on 2026-12-08 at 04:25 UTC, 25 minutes into the 4h candle: a fresh backup, 0059 to 0060 with the
      rehearsal's counts, both services restarted and active, and the panel bundle `6d293be05b93` built from a clean
      worktree of `main` and swapped in (pps.6). Before the migration, the one paid plan had its renewal off, so no
      user was due at the first run.
    - Afterwards one `plan.renewal` job was live, and its first run logged 0 renewed, 0 not done, 0 skipped and 0
      failed, with no renewal row written. The panel answered 200 and served that bundle, `GET /api/notifications`
      answered 401 without identity, and no ERROR, CRITICAL or Traceback line was logged since the restart.
  - [x] PP.5e (D10, D13, D18, D25) The Plan view as ex25: My account opens into General and Plan, the view itself, Renew
    in the grace notice, and the new notices. Risk: item 1 (a move up now cancels a purchase armed for a lower
    plan, changing stored billing state); the rest calls billing routes PP.5a-PP.5d built and verified, and adds
    read-only fields to a response. Route: one writer on Sonnet (context backstop: the parent session is long),
    the move up's cancel inline by the parent, then an independent verifier; the owner reviews the view on the
    fixture server before the PR.
    - The sidebar: My account becomes an expandable entry of the foot, opening upward into General (`/settings`, the
      page of today) and Plan, as Strategies expands.
    - The Plan view, ex25's main frame, styles included: the plan in force with its limits, what is active and the
      balance; the renewal from the balance with its period, saying what the balance covers (D14); the pending
      payment with its network, the user's own address and the amount missing, and cancelling it; the plans by
      month or year, with paying and moving up or down; the history of payments with the balance after each.
    - ex25's other states: moving up (D15), moving down, the renewal on with a short balance, each as ex25 draws it.
      Paying again right after a purchase asks before arming another one (PP.5a).
    - Moving up cancels a purchase armed for a plan below the one moved to, in the move up's own transaction, as
      ex25's dialog says: once the higher plan runs, that purchase would be refused when a payment covered it and
      stay armed for good. A purchase armed for the plan moved to stays.
    - The history shows each payment's transaction, and the view shows the limits of every plan, which are settings
      (S3), so `GET /api/me/billing` adds the transaction to every entry and the limits of each plan.
    - The grace notice gains Renew, leading to the Plan view (D10).
    - The notices of D18 already shipped with PP.5c and PP.5d; nothing is added there.
    - The "Payment guide" button of ex25 is left out (D25).

    Built: the view, the sidebar, the grace notice's Renew, the billing client and the response's new fields by the
    writer; the move up's cancel and the amount's rounding inline by the parent. The backend rules were seen RED on
    an assertion. The writer wrote the view's components before their tests, so their tests were proven by mutation
    instead (the just-bought window, the grace's "extends from", the renewal period, the cancel request); the
    parent's own frontend changes were seen RED first. Where ex25 was silent or the server differs:
    - "Paying again right after a purchase" means the newest purchase is at most ten minutes old; a payment that only
      arrived does not count.
    - The move down's dialog leaves out ex25's "you can choose which before": the server takes that choice only
      during the grace.
    - The history leaves out the renewals not done, which move no money and have their own notice, and ex25's notes
      under some rows, which no ledger field carries.
    - The renewal row is hidden on Free, and an admin with no limit sees the summary and the history only.
    - The amount to send is what is missing rounded up to the next cent, as shown and as copied: a short payment
      can leave a balance with more than two decimals, and an amount rounded down would arrive short and leave the
      purchase armed.
    - Full gates: backend ruff, mypy and pytest green; frontend lint green, and vitest green but for the public
      strategy page test that fails on `main` as well.
    - The independent verifier found every item met and no blocker. On real PostgreSQL a move up cleared a purchase
      armed for the lower plan and kept one armed for the plan moved to; the ledger and dates matched `main`; a
      refused move up changed nothing by hash; a move up and a payment queued on the account lock, and in either
      order no lower plan stayed armed under a higher one, with no double draw; and every flow without an armed
      purchase gave the same rows as on `main`. Its advisory, an amount rounded down to the cent, is fixed above.
    - The owner reviewed every state of the view on the fixture server, the grace notice on My strategies and My
      subscriptions included, before the PR.

    Delivered: PR #207, merged as `1ef18e65eb1d`.
    - Deployed on 2026-12-08 at 14:49 UTC, 169 minutes into the 4h candle, with no migration: production and the
      code's head both at 0060, no purchase armed at the time, both services restarted and active, and the panel
      bundle `1ef18e65eb1d` built from a clean worktree of `main` and swapped in (pps.6).
    - Afterwards one `plan.renewal` job was live. The panel and `/settings/plan` answered 200 and served that bundle,
      `GET /api/me/billing` answered 401 without identity, and no ERROR, CRITICAL or Traceback line was logged since
      the restart.
  - [x] PP.5f (D17, D26) The collection script, run by the owner at home. It may follow the launch: what arrives waits
    in each address. Risk: items 1 and 2 (it signs with the seed and moves real funds, which cannot be undone; a
    wrong address or amount loses them). Route: one writer on Sonnet (context backstop: the parent session is long),
    then an independent verifier, then a live run by the owner on a small payment on each network before it is used
    in earnest. Built by the rules of D26.
    - `scripts/collect_deposits.py`, run at home, never on the server: the BIP39 mnemonic and its passphrase typed
      without echo, as `derive_deposit_keys.py` takes them, reusing its derivation; nothing stored, no file written,
      no private key, seed or signature printed.
    - It takes, per network, how many addresses are assigned and the owner's destination address. The destination
      is validated (TRON Base58Check, BNB Chain EIP-55 when mixed case) and refused when it is a deposit address in
      that range or the gas address.
    - It reads, for every deposit address in the range, its USDT and native balances from public endpoints, and for
      the gas address its native balance. A network whose reads fail is skipped and says so; nothing is sent on it.
    - Preview by default: per address, its index, address, USDT, the estimated cost of collecting it and whether it
      is worth it; per network, the total to collect, the total cost and the gas address's balance against it.
      `--confirm` sends.
    - Sending, per address worth it: the gas address sends the native amount the transfer needs less what the
      address already holds, waits for it to be confirmed, then the address sends its whole USDT balance to the
      destination and the script waits for that receipt. A failure stops that network and prints what was sent and
      what was not; nothing is retried blindly.
    - The transactions are built and signed locally: BNB Chain as a legacy EIP-155 transaction (chain id 56), TRON
      as a protobuf `Transaction` whose id is the SHA-256 of its raw data; ECDSA over secp256k1 with RFC 6979 nonces
      and a recovery id. Nothing a remote endpoint builds is signed.
    - `scripts/print_deposit_addresses.py` gains the count of addresses assigned per network, read on the server,
      which the owner passes to the collection script.
    - The payment scan reads incoming transfers only (TRON `only_to`, BNB Chain's recipient topic), so a collection
      and its gas are never credited to anyone.

    Built: `collect_deposits.py` (the command), `collection_chains.py` (the two networks' clients) and
    `collection_signing.py` (RFC 6979 signing, RLP, EIP-155, TRON's protobuf), all under `backend/scripts/`, nothing
    under `src/`; `derive_deposit_keys.py` shares its prompts and private derivation with them. Most rules were seen
    RED on an assertion against stubs; three were RED on a signature or a missing raise, and two tests a stub already
    passed are covered by the RFC 6979 vector and by mutation. Where D26 was silent:
    - The worth-it rule needs the native coin's price in USDT, so the owner gives it at each run (`--trx-price`,
      `--bnb-price`); no price is fetched or fixed in the code, and a wrong one can only change what is collected.
    - When the gas address cannot pay for every address worth collecting on a network, nothing is sent on it.
    - BNB Chain's gas limit is the node's estimate plus 20%, and its chain id is checked to be 56 before anything
      runs; TRON's fee limit is the estimated energy at the chain's price plus 20%, and the top-up adds the
      bandwidth and, for an address never activated, the activation fees. What the top-up leaves stays in the
      address for the next run.
    - A TRON transaction counts as confirmed once it is in a block, and a token transfer only when its result is
      `SUCCESS`. A send whose answer is lost or does not match is reported as possibly on the chain, never retried,
      and stops that network.
    - `print_deposit_addresses.py` exits 1 when it cannot read the counts, still printing the addresses.
    - Cross-checked in a scratch environment: EIP-155's published example byte for byte; BNB Chain transactions
      identical to `eth-account`'s and TRON signatures identical to `tronpy`'s; the TRON encoder rebuilt 86 of 86
      token transfers and 116 of 117 TRX transfers of a real block byte for byte (the other carries a field it never
      emits).
    - Backend gate: ruff, mypy and pytest green.
    - The independent verifier found every item met and no blocker. Over a fake chain it decoded every transaction
      the script signed with independent libraries: each top-up from the gas address to the deposit address, each
      USDT transfer signed by the deposit address at its index to the real USDT contract, for the destination and
      the whole balance, chain id 56, in the order top-up, confirmation, transfer. Preview and every refused
      destination sent nothing; a failed read skipped only its network; every failed, lost or unconfirmed send
      stopped its network with what was and was not sent; no secret appeared in any output; and the two existing
      scripts behaved as on `main` but for the new counts. Its advisories: a mistyped mnemonic is accepted, as at
      PP.5b, and shows empty addresses; a node answering that it already holds a transaction is reported as not on
      the chain, which at worst leads to a second attempt that fails for lack of balance and costs its gas, never to
      a second transfer of the funds.

    Delivered: PR #210, merged as `b91ab8b88e4a`.
    - Scripts only: no migration, no restart and no panel bundle. On 2026-12-09 the server's checkout was pulled to
      `b91ab8b88e4a` as the `strategy` user; `print_deposit_addresses.py` printed the same addresses as before and 0
      addresses assigned on each network.
    - The live run used a payment from a secondary account: 5 USDT to the first deposit address on each network,
      after which the server counted 1 address assigned on each. The preview, run at home, read 5 USDT on both
      addresses, which were the server's own, so the mnemonic typed was the right one.
    - BNB Chain: collecting cost 0.0000036387 BNB (under a cent), so the address was worth collecting. Once the gas
      address held BNB, `--confirm` sent the top-up and then the whole 5 USDT, each sent and confirmed, and the USDT
      reached the owner's wallet. The network is proven end to end: payment, reading, collection.
    - TRON: collecting the 5 USDT would have cost 14.7415 TRX, about 3.98 USDT, 80% of it, so the address was skipped
      even at `--max-cost-pct 50`, as D26 expects of a small TRON payment. TRON's send path has therefore not run
      live; it rests on the cross-checks above. The 5 USDT stay in that address until a run where collecting is
      worth it.
- [x] PP.6 (S8, S9, D25, D28) The guide, the terms and the privacy policy, with their versions bumped. Route: inline,
  by the parent (one unit). Risk: none of the six items: texts, a link and two version strings; the bump asks every
  user to accept again, as intended. The content was drafted and approved before it was written (D28).
  - The Guide gains a "Your payments" card, for every user, after the exchange and author cards: choosing the
    network, copying the exact address, checking what arrives, a short payment, and when it is credited. It expands
    the four steps of the Plan view's pending payment. Its tags name the two networks as the Plan view does.
  - The pending payment gains ex25's "Payment guide" button (D25), beside "Cancel the purchase", which opens
    `/guide#payments`. The Guide scrolls to the card named by its hash, since a router navigation does not.
  - The terms' "Price" section becomes "Plans and payments", by D28.
  - The privacy policy says payments are public on their networks, names TronGrid, NodeReal and BNB Chain's public
    nodes as seeing the deposit addresses looked up and not whom they belong to, and keeps the balance's movements
    like the records of trades.
  - Versions: terms `2026-12-09-draft-2`, privacy `2026-12-09-draft-15`.

  Built: RED seen on an assertion for every new rule (the payments card and its order, its network tags, its texts in
  both locales, the scroll to the hash, the button and its link, the terms section, the three privacy lines and the
  two versions); the test that nothing scrolls without a hash passed at once and is proven by mutation (scrolling
  unconditionally turns it red). Two earlier tests were updated on purpose: the Guide now opens the first entry of
  three cards, and PP.5e's test that no payment guide is offered (D25) is replaced by the button's.
  - Full gates: backend ruff, mypy and pytest green; frontend lint and vitest green.
  - The owner reviewed the payments card, the button, the terms and the privacy policy on the fixture server before
    the PR.

  Delivered: PR #212, merged as `54758c07b368`.
  - Deployed on 2026-12-09 at 16:31 UTC, 31 minutes into the 4h candle, with no migration: production and the code's
    head both at 0060, no purchase armed at the time, both services restarted and active, and the panel bundle
    `54758c07b368` built from a clean worktree of `main` and swapped in (pps.6).
  - Afterwards one `plan.renewal` job was live. The panel, `/settings/plan`, `/guide` and `/terms` answered 200 and
    served that bundle, `GET /api/me/billing` answered 401 without identity, and no ERROR, CRITICAL or Traceback line
    was logged since the restart. Every user accepts the new terms and privacy policy at their next visit.
- [ ] PP.7 (D27) Deferred, not scheduled: two more networks, Polygon PoS and Ethereum, beside BNB Chain and TRON.
  BNB Chain, proven end to end, and TRON already give users two ways to pay. Both new networks are EVM networks, so
  they are built as one network parameterised by chain id, USDT contract and gas coin, reusing BNB Chain's payment
  reader and the collection's EIP-155 signing. Before it is built: the USDT contracts are confirmed on each network's
  explorer, the exchanges' withdrawal fees of that moment are read again, and D27's derivation question is settled.
  Risk: items 1 and 2.

## Decisions

- D1 (2026-12-01) S1 to S9 as written above.
- D2 (2026-12-01) The verification reads each network's public explorer API, never an exchange's deposit history: that
  would need a key of the owner's, and the vault holds one key per user and exchange, so sealing it would replace the
  owner's trading key.
- D3 (2026-12-01) ex22 is the spec for PP.2, styles included. Besides the seat strip and the Plan column, it changes
  ex16's table: the Mode column goes, and the user's mode becomes a dot before the Positions count, gain when live and
  grey when simulated, as the mode badge shows them; under the brake each user keeps their own mode, and the brake is
  told by the badge and the (i) of Positions. Identity is capped at 140 px with an ellipsis, the full name leading its
  tooltip. A user without a seat has a hollow, dashed plan pill. The Pair dot of the position tables keeps its amber
  for a simulated origin (decision 65); unifying it with the badge would be a change of its own.
- D4 (2026-12-01) The seats to free are the ones held beyond the limit minus the margin, oldest sign-in first, a
  seat never signed into counting as the oldest. The admin's seat is freed last, since the admin has no limit (S3).
  Until plans exist (PP.3) every other user is free, so PP.1 orders by sign-in alone; PP.3 puts paying users between
  free users and the admin. A margin not below the limit is refused: it would free every seat.
- D5 (2026-12-02) Free allows 2 own strategies and 2 subscriptions, not 1 and 1: one of each leaves a new user
  unable to compare two strategies or try two authors before choosing, and the step to Pro's 10 and 10 still gives a
  reason to pay. Every plan's limits are settings, so a limit that proves too tight or too loose changes on the server
  without a release.
- D6 (2026-12-02) Until payment exists (PP.5) the admin can assign a plan by hand, always with an end date, and every
  assignment is recorded (who, when, which plan, until when). It is the same "plan until a date" a payment buys, so
  PP.4's grace and PP.5's extension apply to it unchanged; a plan with no end date was rejected, since it would need a
  state of its own that every later rule must skip. The code shows the admin can assign plans and under which rules;
  the record keeps each assignment traceable.
- D7 (2026-12-02) ex23 of `openspec/changes/panel-redesign/visual/project/Redesign.html` is the spec for assigning a
  plan, styles included. It lives in the Users table of ex22, with no view of its own: the plan pill is the button,
  adding no width to the table, and it opens a panel under the cell, as the alert expiry's does (ex13). The panel
  shows the plan of today, Free, Pro or Premium, the end date a paid plan needs (after today), and "+1 month" and
  "+1 year", which count from the date in force while the plan runs and from today otherwise, as a payment would.
  Going back to Free says what stops opening; a date that has passed is marked and cannot be saved. The admin's row
  keeps "No limit" and no button. The record of assignments is not shown in the panel.
- D8 (2026-12-02) The seat survey is stored, not read live. The seat margin job, which already reads the seats every
  10 minutes, keeps what it read: per user, whether they hold a seat and the last sign-in Cloudflare reports, and,
  for a seat lost, when and why: `MARGIN` when the job freed it, `EXPIRED` when it went without the job freeing it.
  `/users` reads that, so the API never calls Cloudflare and the tooltip can say since when and why. Reading live
  was rejected: the API would need the Cloudflare token, every load would wait on Cloudflare, and no date or cause
  could be told. It stores something new about each user, so the privacy policy says so and its version is bumped.
- D9 (2026-12-03) ex24 of `openspec/changes/panel-redesign/visual/project/Redesign.html` is the spec for a plan that
  lapses, styles included. During the 7 days of grace an amber notice over My strategies and My subscriptions says
  until when the grace runs, what the plan it falls back to allows and how much is active, and opens a dialog to
  choose what stays active: the active strategies and subscriptions, each with since when and whether it holds an
  open position, with boxes that cannot pass the limit. It opens with the oldest marked, what stays by default (S6),
  so saving untouched changes nothing. A saved choice turns the notice grey with "Change". Two notices in
  Notifications: when the grace starts and a day before it ends. After the grace, an out-of-plan row says so beside
  its name. A plan renewed during the grace ends the notice, and the choice is not used. The alternative, choosing
  by disabling or unsubscribing, was rejected: disabling closes at market, which out of plan exists to avoid.
- D10 (2026-12-03) Once payment exists (PP.5), the grace notice also offers renewing the plan, leading to where the
  plan is managed: renewing during the grace is the way out that needs no choice.
- D11 (2026-12-03) Once a choice is saved, only what it keeps goes on opening after the grace: what was active and
  left out is out of plan even when the choice keeps fewer than the limit allows, so an empty choice keeps nothing.
  The notice and the dialog say exactly that, and what the screen says is what runs. Everything active when the
  choice is saved is stored, kept or left out, so a strategy enabled or a subscription made later is not left out:
  it ranks after what was kept, within the limit. Filling the room the choice leaves with the oldest was rejected:
  the user could not leave something out on purpose, and the notice would say "nothing" while two kept opening.
- D12 (2026-12-03) Pro costs 10 USDT a month and Premium 20. Each is also sold by the year at the price of ten
  months, 100 and 200 USDT, extending the plan by twelve months instead of one. Every price is a setting, as the
  limits are (D5), so it changes without a release. Pro is below TradingView's cheapest plan with webhook alerts,
  which an author already pays and a subscriber does not need. Premium costs twice Pro for two and a half times the
  limits, so each strategy or subscription costs less there. `docs/advantages.md` keeps that comparison.
- D13 (2026-12-03) The plan is managed on a view of its own, "Plan", under My account, which becomes an expandable
  entry of the sidebar. The view shows the plan in force with its limits, changing it, the balance, paying (the
  charge, the network, the address and the amount) and the history of payments. It is named "Plan" and not
  "Subscriptions", which already names subscribing to a strategy. A card in My account was rejected: the history of
  payments needs room of its own. The renewal the grace notice offers (D10) leads here.
- D14 (2026-12-03) A plan can renew itself from the balance. It is off by default, and a tooltip says that turning it
  on, with the next period deposited, renews the plan by itself. The user chooses the period, a month or a year, and
  the view shows what the balance buys of each, so nobody renews by the month without seeing that a year gives more.
  On the plan's date exactly that period of the plan in force is drawn; if the balance does not cover it, nothing is
  drawn and the grace starts. Another period is never drawn instead: the user decides about their money and their
  account. Turning it off is cancelling: the plan runs until its date, then the grace.
- D15 (2026-12-03) Moving up a plan applies at once and moves the date: the time left is converted at the ratio of
  the two prices, of the same period as the one paid, and nothing is charged. 10 days left of Pro (10 USDT) become 5
  of Premium (20). It is rounded up to a whole day, in the user's favour, since a plan ends at the end of a day.
  Before confirming, the view says what the remaining days become and the new date, and that every renewal from
  there is a full period. Moving down applies at the end of the period: the user chooses the plan the next renewal
  buys and keeps what they paid for until its date; moving down at once would leave out of plan what exceeds the new
  plan in the middle of a paid period. Charging the difference and keeping the date was rejected: a difference of a
  few USDT is often below an exchange's minimum withdrawal, pays its full withdrawal fee, and would leave the new
  plan waiting on a transfer. Months and years are calendar ones, as the admin's "+1 month" already counts them
  (`frontend/src/features/users/plan.ts`); the conversion is a ratio of prices, so a month's length does not enter
  it.
- D16 (2026-12-03) Each user pays into a deposit address of their own on each network, so a transfer is theirs by
  where it arrives and its amount can be exactly the price. The addresses are derived from an extended public key per
  network (BIP32): the first time a user pays, the next index is assigned to them, with nothing opened by hand. The
  server holds no private key and cannot move what arrives; a leak of the extended key shows the payments and moves
  nothing. A user's address never changes, so it can be saved in an exchange's list of allowed withdrawal addresses.
  Paying a plan arms its purchase and shows the address and what is missing (the price less the balance); whatever
  arrives is credited (S8), and the armed purchase is made once the balance covers it. Nothing expires. A tagged
  amount per charge (the price with an identifying tag in its last decimals, sent to one shared address) was
  rejected: the amount sent would differ from the published price, and the tag would stay behind as a balance of a
  few hundredths that a user trying one month never asked for.
- D17 (2026-12-03) What arrives is collected by a script the owner runs on their own computers at home: it lists the
  addresses holding funds, signs locally with the seed typed at run time and never stored, and sends everything to
  the owner's main wallet. On TRON each transfer out of an address burns energy paid in TRX, so the script collects
  only the addresses worth it. The server collecting by itself was rejected: it would need the seed, and the server
  would become the first place able to move funds, where today a break-in can trade but not withdraw (a key with
  withdraw permission is refused) and the seed would also control every future address. A hardware wallet signing
  instead is not needed on trusted computers and can be added later. Forwarding contracts, which let the server
  trigger a collection that can only reach the owner's address, wait until the volume justifies writing and
  deploying them on both networks.
- D18 (2026-12-04) ex25 of `openspec/changes/panel-redesign/visual/project/Redesign.html` is the spec for the Plan
  view, styles included: My account opens in the sidebar into General and Plan; the plan in force with its limits and
  the balance; renewal from the balance with its period; the pending payment with the network, the user's own
  address and the amount missing; the plans by month or year; the history of payments with the balance after each;
  moving up and down (D15); the grace notice with Renew (D10); and the notices of a payment received, short, arriving
  with no pending purchase, and of a renewal done or not done.
- D19 (2026-12-04) Deriving the addresses adds one dependency, `pycryptodome`, for Keccak-256, which both networks'
  addresses hash with; the standard library's SHA3-256 pads differently and gives other addresses. The point
  addition of BIP32's public derivation and Base58Check are written in the code, on public data only, and pinned by
  BIP32's published test vectors. `bip_utils` was rejected: it brings many dependencies for the little used here.
- D20 (2026-12-04) How the balance buys a plan, reading S5, S8, D14-D16. A plan date is the last second of its day
  in UTC, and a period adds one or twelve calendar months, the day clamped to the target month's last, as the admin's
  "+1 month" does.
  - **The ledger.** Every movement of the balance is a row that is never changed: a payment adds, a purchase
    subtracts, a move up subtracts nothing, and each row keeps the balance after it, never below zero. A payment is
    credited once, by its network and transaction.
  - **What a purchase extends.** Buying a plan for a period draws its price, the price at the moment of buying, and
    sets the date:
    - with no plan in force (Free, or past the grace), from the end of today;
    - while the same plan runs, from its date;
    - during the grace, from the old date, whichever plan is bought, so paying late gains nothing;
    - for a higher plan while a lower one runs, from the date the move up gives (below).
  - **Lower plans.** Buying a lower plan while a higher one runs is refused: a move down applies at the end of the
    period (D15), so it is chosen as the plan the renewal buys.
  - **Moving up.** It is only possible while the plan runs, before its date; during the grace there is no time left
    to convert. The time left is multiplied by the ratio of the two plans' prices for the period of the last
    purchase, a month when the plan was assigned by the admin, and rounded up to the end of its day. It clears a
    move down chosen before.
  - **Purchases and the move down.** A purchase clears a move down chosen before: buying names the plan wanted.
  - **The armed purchase.** Paying arms one purchase per user, replacing any other, with the same rules checked when
    it is armed. When the balance already covers it, it is bought at once and nothing stays armed. Otherwise it
    waits, with what is missing, the price less the balance, until a credited payment covers it; it can be
    cancelled, and nothing expires.
  - **The renewal settings.** The renewal is off by default, with a month as its period. The move down is the plan
    the next renewal buys, lower than the plan in force; none means the same plan.
- D21 (2026-12-05) How the deposit addresses are derived, reading D16, D17 and D19.
  - **The paths are BIP44's.** TRON uses `m/44'/195'/0'`, and BNB Chain uses `m/44'/60'/0'`, Ethereum's path, as
    the wallets that hold BEP20 tokens do. The server holds each account's extended public key, and a user's address
    is `0/index` below it. With the standard paths, a common wallet restored from the same mnemonic shows the same
    addresses, which is how the owner checks them and how PP.5f's collection can be cross-checked.
  - **The networks are named `TRON` and `BSC`** in storage and in the API. The settings `DEPOSIT_XPUB_TRON` and
    `DEPOSIT_XPUB_BSC` hold the extended keys. Either may be unset, and then that network is not offered.
  - **The address is stored when it is assigned**, with its index. PP.5c reads the stored addresses rather than
    deriving them again. Replacing an extended key later leaves the addresses already given unchanged, and they
    still belong to the old key.
  - **Indexes start at 0** and are never reused. The next index is the highest assigned on that network plus one,
    decided under a per-network advisory lock.
  - **Assignment takes a request**, never a read. Opening the Plan view assigns nothing. The address is assigned
    when the user asks for it to pay.
- D22 (2026-12-05) Where payments are read, revising D2 for BNB Chain. BscScan's free API was retired, and Etherscan's
  API V2 serves BNB Chain only on a paid plan. BNB Chain's own public nodes refuse the log query that finds transfers.
  So BNB Chain is read through NodeReal's MegaNode, the provider BNB Chain's migration guide names, on its free plan.
  TRON is read through TronGrid, with a free key for a higher rate limit. Each key is a setting of the system,
  `NODEREAL_API_KEY` and `TRONGRID_API_KEY`, created by the owner. Neither is an exchange key, and neither goes to
  the vault. D2's reason stands: no exchange's deposit history is read. A network whose key is missing is not read,
  and it is not offered either.
- D23 (2026-12-06) A transfer that reached an address before the address was given to a user is not credited. Every
  address belongs to the collection wallet, and its first one is the address the wallet itself shows, so money there
  before the assignment is not the user's: it stays in the wallet, and the scan logs it as a warning. TRON is read
  with each address's whole history and BNB Chain's first read looks back a day or more, so the scan tells the two
  apart by each transfer's block time against the address's `created_at`, with ten minutes of grace for the
  difference between the server's clock and the chain's. A transfer whose time cannot be read stops that network's
  read, as an unreadable amount does.
- D24 (2026-12-07) How the renewal runs, reading D14, D15 and D20.
  - **When.** A job, every five minutes by default (a setting), takes each user whose renewal is on, whose paid plan
    has reached its date and is still in its grace, and who has no renewal recorded for that date. It runs at the
    date, not before it: a move down is a purchase of a lower plan, which D20 allows only once the plan no longer
    runs, and during the grace a purchase counts from the old date, so the minutes between the date and the run
    cost nothing. Past the grace it does nothing: a purchase then counts from the end of the day it is made (D20),
    which is a new plan, not a renewal. A deleted account is not renewed.
  - **What it buys.** The renewal's period of the plan the renewal names, while that plan is still lower than the
    plan in force (the admin's assignment can leave it otherwise), and otherwise of the plan in force, at the price
    of that moment. The purchase row is marked automatic. As any purchase, it clears the move down, so the next
    renewal buys the plan now in force. It leaves the armed purchase in place: one is armed only while the balance
    does not cover it, and the payment on its way was sent for it.
  - **When the balance does not cover it.** Nothing is drawn, and a ledger row of a new kind, `RENEWAL_NOT_DONE`,
    records the plan and period it would have bought, its price, the balance of that moment and the plan's date,
    with an amount of zero, marked automatic. The row is what its notice reads, so the notice never changes with a
    later balance or price, and it is the mark that the date was tried: the job does not try that date again. From
    there a payment buys only an armed purchase (D20), and renewing during the grace is the user's (D10). Deriving
    the notice from the current balance, and retrying on every run of the grace, was rejected: the notice would
    rewrite itself, and a payment would renew a plan the user had not asked to renew again. The price is kept in
    the column that keeps a payment's armed price, its check widened to this kind.
  - **The notices.** A renewal done and a renewal not done are notices read from those rows, as ex25 shows them:
    the plan renewed by itself, what was drawn, the new date and the balance; or the plan not renewed, the balance
    that did not cover the period's price, nothing drawn, and the end of the grace that starts.
- D25 (2026-12-08) The "Payment guide" button of ex25's pending payment ships with PP.6, which writes the guide's
  payment section (S9): the button and what it opens arrive together. PP.5e ships without it, so the view never
  links to a guide that does not yet explain paying.
- D26 (2026-12-08) How the collection runs, reading D17 and D21.
  - **The gas.** A deposit address only receives USDT, and moving it needs the network's native coin. The gas comes
    from an address of the same seed outside the deposit account, `m/44'/195'/1'/0/0` on TRON and `m/44'/60'/1'/0/0`
    on BNB Chain, which the owner funds with a little TRX and BNB. For each address collected the script sends it the
    native amount the transfer needs, then moves the USDT. Funding each address by hand was rejected as manual work
    on every run, and renting TRON energy from a market as a third-party service that changes its terms. Common
    wallets restored from the mnemonic do not show that account, so the script prints its address and balance.
  - **The destination** is the owner's main wallet, given per network at each run and shown in the preview. It is
    never a deposit address: every deposit address is a user's, the first one included (D23).
  - **What is worth collecting.** An address is collected when the estimated cost of collecting it is at most a
    share of its USDT, 10% by default (`--max-cost-pct`). On BNB Chain the cost is a few cents and every payment
    passes; on TRON a transfer's energy is burned in TRX, so a single month's payment may wait until more arrives.
    The cost is read from the chain at run time (TRON's energy and bandwidth prices, BNB Chain's gas price), never
    fixed in the code.
  - **The endpoints.** BNB Chain is read and written through a public RPC endpoint, which answers balances, nonces,
    gas price and raw transactions without a key; TronGrid serves TRON, with `TRONGRID_API_KEY` from the environment
    when set. No call carries the seed, a private key or anything derived from them but signed transactions and
    public addresses.
  - **No new dependency.** Signing is written in the code over the existing secp256k1 module, with RFC 6979 nonces
    and low-s signatures, and pinned by EIP-155's example transaction, whose published signature is RFC 6979's;
    the signatures and the TRON encoding are cross-checked once against independent libraries in a scratch
    environment, as PP.5b's derivation was.
- D27 (2026-12-09) Which further networks, and the question they raise. Deferred with PP.7.
  - **Weighed:** Arbitrum One, Polygon PoS, Ethereum, Solana and TON. Solana and TON are set aside: their ed25519
    keys, their own derivation and their token models (associated token accounts, jetton wallets) mean a new
    reader, new signing and a new collection, the riskiest parts of this change. The EVM networks reuse BNB Chain's.
  - **Polygon PoS over Arbitrum One.** In November 2026 withdrawing USDT from Binance cost about 0.03 USDT on
    Polygon and about 0.3 on Arbitrum, and collecting on Polygon costs about a tenth of a cent. Arbitrum adds little
    that BNB Chain and Polygon do not cover. Polygon's drawback is that exchanges pause its deposits and
    withdrawals for its hard forks, for hours, while BNB Chain stays open.
  - **Ethereum, for its reach:** every exchange and wallet supports it. Withdrawing USDT cost about 0.6 to 0.8 USDT
    (Binance and Bybit, November and December 2026), and collecting costs from cents to dollars with congestion,
    which `--max-cost-pct` absorbs. Both are below TRON's, whose collection cost about 4 USDT per address on
    2026-12-09. TRON stays, as it is built.
  - **The contracts.** Polygon's USDT became USDT0 at the same address; Ethereum's is Tether's original, whose
    `transfer` returns no value, so a collection is judged by its receipt's status, as on BNB Chain.
  - **Open: the derivation.** On EVM networks one key is one address on every chain. If Polygon or Ethereum
    shared BNB Chain's deposit account, index N could be one user's on BNB Chain and another's on Polygon, and a
    payment sent to the right address on the wrong network would credit someone else. Either each network gets
    its own account below the seed (`m/44'/60'/1'` is the gas account) or a user keeps one index on every EVM
    network. To be decided before PP.7 is built.
- D28 (2026-12-09) What the terms say about plans and payments, and where the payment guide lives.
  - **The terms** replace "the service is free today" with: the plans, their limits and price shown before choosing;
    payment in USDT to the user's own deposit address, verified on its network, the exchange's and the network's
    fees borne by the user; a transfer on another network, of another token or to another address lost; every
    payment credited to a balance that is not refunded, not converted into money and not transferred (S8); the
    plan's date, the automatic renewal, the 7 days of grace and what stays active after it (S5, S6); a price change
    applying from the next purchase or renewal, never to a plan already bought; the balance and the plan's time lost
    when an account is deleted.
  - **Closing the service.** Users are told at least 30 days before, and the plans in force run until that day.
    Whether the unused balance is refunded then is left open, marked `[TO BE DEFINED]` like the terms' other
    pending blanks: a balance that is never refunded, even when the provider is the one who stops, may not hold
    under consumer protection law, so it goes to the owner's lawyer.
  - **The payment guide** is a card of the Guide, for every user, rather than a page of its own: the Guide already
    holds the recommendations, foldable and tagged, and the pending payment's button opens it at the card.
