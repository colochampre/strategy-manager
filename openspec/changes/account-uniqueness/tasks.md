# Tasks: Account uniqueness

One live account per person (CUIT), and one app user per exchange account. Today neither is enforced: two accounts may
share a CUIT, and two users may save the same exchange key. One branch per PR, cut from an up-to-date `main`, in
order. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

- **S1 One live account per CUIT.** A sign-up whose CUIT another live account holds is refused, with a message that
  says the CUIT is registered in another account and where to write. A deleted account holds no CUIT, so it frees
  its own. Concurrent sign-ups with one CUIT: one succeeds, the other is refused, never a server error.
- **S2 One user per exchange account.** Saving a key is refused when another user has an active key for the same
  exchange account: the same key on any exchange, or, on Bybit, any key of the same Bybit account. The same user
  re-saving or rotating their own key is never refused. A deactivated or deleted key frees it.
- **S3 Existing keys are covered.** The keys stored before S2 are given what S2 compares, so the rule holds against
  them too.
- **S4 The terms and the privacy policy say so**, and their versions are bumped once, with S2.

## Tasks

- [x] AU.1 (S1, D1) One live account per CUIT. Risk: items 1 and 2 (a migration that adds a unique index to `users`;
  the sign-up's identity guard) and 3 (a new refusal of `PUT /me/profile`). Route: one writer on Sonnet (context
  backstop: the parent session is long); the parent runs the full gates, then an independent verifier.
  - Migration 0061: a unique index on `users (cuit)`. Production was checked first (2026-12-09): no CUIT is held by
    more than one live account.
  - `give` maps the index's violation to a typed error, as the display name does; `PUT /me/profile` answers 409
    `CUIT_TAKEN`; the sign-up form says so in both locales.

    Built: migration 0061 and the model index `ux_users_cuit`; `CuitTakenError` raised by `give` from the index's
    violation (no savepoint: like the display name, the router rolls the session back, as for
    `PROFILE_ALREADY_GIVEN`); `PUT /me/profile` answers 409 `CUIT_TAKEN`; the form shows `signUp.cuitTaken` in the
    form's alert line (not under the CUIT field, whose value is valid), with `{{contact}}` taken from
    `LEGAL_CONTACT`. RED seen on an assertion for the router refusal, the concurrent forms, the repository wait and
    the migration index, and for the frontend mapping and both locales. The deleted-account and the NULL-collision
    tests passed at once and were proven by mutation (the deletion skipped; the index made `NULLS NOT DISTINCT`).
    The concurrency is serialized by the unique index itself: the repository test holds the first `give` open and
    shows the second waits (`not task.done()`, a lock wait in `pg_locks`), then is refused once the first commits. The
    existing refusals (`PROFILE_ALREADY_GIVEN`, `PROFILE_INVALID`) keep their own tests, which stay green. One
    existing router test gave two users one CUIT and now gives each its own.
    Verified: an independent verifier passed the logic (only `give` and the account deletion write `cuit`, and the
    deletion clears it; a refusal stores neither the profile nor an acceptance) and found that `users` outlives other
    modules' truncates, so tests in `tests/admin` and `tests/identity` that left a user with one shared CUIT collided
    depending on the order they ran in. Each module that keeps users now has a CUIT of its own; both orders pass.
    Gates: ruff, mypy, the full backend suite (one unrelated concurrency test,
    `test_archive_vs_allocate_concurrency.py::test_disable_wins_lock_first_allocation_in_lock_reread_sees_disabled_skips`,
    failed once under the full suite's load and passed five runs out of five alone), `npm run lint` and the full
    frontend suite. Advisories left open: a refused sign-up writes no log line, and no test pins that `give`
    re-raises an unrelated integrity error.
    Delivered: PR #215, merged with PR #214 (a strategy's breadcrumb names My subscriptions when opened from it, and
    Sign out asks first) as `122c6b49a990`. Rehearsal on a copy restored from a fresh backup (2026-12-09): the
    upgrade took 583 ms, the downgrade and the second upgrade left every stored row the same, and a repeated CUIT was
    refused. Deploy 2026-12-09 20:05 UTC: no CUIT held twice beforehand, backup taken, production at 0061 with
    `ux_users_cuit`, both services `active`, panel bundle `122c6b49a990` served, `PUT /api/me/profile` answers 401
    without identity, no ERROR, CRITICAL or Traceback line since the restart.
- [ ] AU.2 (S2, S3, S4, D2-D4) One user per exchange account. Risk: items 1, 2 and 3. Route as AU.1. Planned when it
  starts.

## Decisions

- D1 (2026-12-09) **The refusal names the reason.** Saying a CUIT is already registered tells whoever types it that
  the person has an account. It is said anyway: a CUIT is public in Argentina, and the person who owns it needs to
  know why they cannot sign up and whom to write to. The owner's own second account, which shared their CUIT, was
  deleted before the constraint.
- D2 (2026-12-09) **What identifies an exchange account.** On Bybit, the account's user id that `GET
  /v5/user/query-api` already returns when a key is saved, so two different keys of one account are caught. On every
  exchange, a fingerprint of the API key: an HMAC with a secret of the server's own, never the vault's master key, so
  the fingerprints reveal nothing without it and rotating the master key changes none of them. Binance offers no way
  to read the account from the server (decisions 24 and 30), so there the same key is caught and a different key of
  the same account is not.
- D3 (2026-12-09) **A Bybit key whose payload has no user id is saved**, with its fingerprint only, and the save logs
  it: refusing it would refuse every key the day the payload changes.
- D4 (2026-12-09) **Existing keys are backfilled by a script the owner runs on the server**, which opens each active
  key from the vault, as the probes do, and, on Bybit, reads its account id with that key.
