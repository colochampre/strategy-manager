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
- [x] AU.2 (S2, S3, S4, D2-D5) One user per exchange account. Risk: items 1 (a migration adding columns and two
  unique indexes to `exchange_credentials`), 2 (credentials and a new server secret) and 3 (a new refusal of
  `PUT /credentials/{exchange}`). Route: one writer on Sonnet (context backstop); the parent runs the full gates, then
  an independent verifier.
  - A setting `credential_fingerprint_key` (base64, 32 bytes). Unset or unusable, the save answers 503 and logs one
    ERROR, as an unusable master key does (D5).
  - Migration 0062: `exchange_credentials.api_key_fingerprint` (hex HMAC-SHA256 of the API key under that secret)
    and `exchange_credentials.exchange_account_id` (Bybit's `userID`), both nullable (rows saved before carry neither
    until the backfill), and two partial unique indexes, on `(exchange, api_key_fingerprint)` and on
    `(exchange, exchange_account_id)`, each `WHERE is_active` and the column not null. Mirrored in the model.
  - The Bybit inspector reads `userID` from the `query-api` payload it already fetches; a payload without it saves
    the key with its fingerprint only and logs a WARNING (D3).
  - The vault stores both; a violation of either index becomes the outcome `EXCHANGE_ACCOUNT_TAKEN`, 409. The same
    user's re-save or rotation supersedes their own row first, so it never collides with itself.
  - The panel's key form shows the refusal in both locales.
  - `backend/scripts/backfill_credential_identity.py` (D4): previews by default, `--confirm` writes; prints counts
    only.
  - The terms say one account per person and each exchange account in one user only; the privacy policy says what
    is kept (a fingerprint of the key, the Bybit account id) and why. Both versions bumped.
  - A refused sign-up (`CUIT_TAKEN`) logs one INFO line naming no CUIT (an AU.1 advisory).

    Built: migration 0062 and the model's two columns and indexes
    (`ux_exchange_credentials_active_key_fingerprint`, `ux_exchange_credentials_active_exchange_account`);
    `KeyFingerprinter` beside `EnvelopeCipher` (HMAC-SHA256 hex, a 32-byte base64 secret validated like the master
    key); the setting `credential_fingerprint_key`; `PermissionSnapshot.account_id`, read by the Bybit inspector from
    `userID` of the `query-api` payload it already fetched (an integer or a numeric string; absent or unusable gives
    `None` and one WARNING naming no id). `SaveCredential` takes the fingerprinter as an optional keyword and hands
    the vault a `CredentialIdentity`; the vault stores both values and maps a violation of either index, recognised
    by constraint name, to `ExchangeAccountTaken`, which the use case answers as `EXCHANGE_ACCOUNT_TAKEN` (409, a
    detail naming only the exchange). The route builds the fingerprinter through `fingerprinter_or_503` and
    `save_credential_for(session, settings)`, split from `get_save_credential` so a test hands it its own `Settings`.
    The key form shows `accountTaken` in both locales; the terms (`eligibility.oneAccount`) and the privacy policy
    (`stores.keyIdentity`, `retention.keyIdentity`) say it, and the versions are bumped to terms `draft-3` and
    privacy `draft-16`. `scripts/backfill_credential_identity.py` previews by default and writes with `--confirm`,
    prints counts per exchange, skips and counts a row that would collide, and fills only NULL columns. The refused
    sign-up logs one INFO line.
    Revised before review: the fingerprinter, first optional on the use case, is required, because the store
    scripts (`credential_cli.py`) built the use case without one and saved keys compared with nobody's, against D5.
    The scripts now refuse to start without a usable `CREDENTIAL_FINGERPRINT_KEY`, as the route answers 503 (RED on
    `saver is None`); the tests take their own `Settings` instead of changing the process's. The privacy retention
    line said the identity goes "with the key", but a deleted or replaced key's row is kept, deactivated, until the
    account is deleted; it now says so. `store_pionex_credentials.py` still writes the vault directly with no
    identity: no Pionex adapter places orders (see "Open risks" in `CLAUDE.md`).
    Verified: an independent verifier passed S2-S4 and D2-D5 with no blocker. Advisories left open: the backfill's
    preview counts two pre-rule rows holding one key as both writable (only `--confirm`, which writes the first,
    counts the second as a collision); the preview opens every key and reads Bybit, so it runs on the server; a
    Bybit read the backfill cannot make is counted, not logged. Gates: ruff, mypy and the full backend suite exit 0;
    `npm run lint` and the full frontend suite (202 files, 4,799 tests) green.
    Choices where the spec was silent: a Bybit account id the backfill
    cannot read still gets its fingerprint and is retried by the next run; the backfill leaves `updated_at` alone.
    RED seen on an assertion for the vault refusals, the stored identity, the use case's identity and refusal, the
    inspector's account id and warning, the migration's columns and indexes, the log line, the version pins and the
    legal pages; the frontend mapping and form text pass only with the entry present (removing it fails three
    tests). The tests that passed at once were proven by mutation on the indexes: dropping `is_active` from the
    predicate failed the re-save and the deactivated-key tests; `NULLS NOT DISTINCT` failed the no-identity test and,
    on the migration, the NULL test; dropping `exchange` from the key failed the other-exchange tests; removing
    `fingerprinter=` from the wiring failed the wiring tests; dropping the new `OUTCOME_STATUS` entry failed the
    coverage test.
    Delivered: PR #217, merged as `40e811000fec`. `CREDENTIAL_FINGERPRINT_KEY` was generated on the server and
    appended to `backend/.env` as the `strategy` user without being printed; read back, it decodes to 32 bytes.
    Rehearsal on a copy restored from a fresh backup (2026-12-10): the upgrade took 658 ms and left every stored row
    the same; on the copy, a second active key with an active key's fingerprint or account id was refused, an inactive
    key could repeat a fingerprint, and the downgrade and the second upgrade left every row the same. Deploy
    2026-12-10 13:34 UTC: backup taken, production at 0062 with both columns and both indexes, both services
    `active`, panel bundle `40e811000fec` served, `PUT /api/credentials/bybit` answers 401 without identity, no
    ERROR, CRITICAL or Traceback line since the restart. Backfill on the server: the preview found the three active
    keys (binance 2, bybit 1) writable with no collision and the Bybit account id readable; `--confirm` wrote all
    three. Every user accepts the new terms and privacy versions at their next visit.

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
- D5 (2026-12-09) **Without its secret, no key is saved.** A save that cannot compute the fingerprint answers 503,
  as one without a usable master key does, instead of saving a key nothing compares: a missing setting would
  otherwise switch the rule off without a word. The secret is generated on the server, into its `.env`, before the
  deploy, and never printed.
