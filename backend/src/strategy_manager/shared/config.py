"""Application configuration.

Every value is read from the environment. Nothing here has a production-safe
default except the safety switches, which default to the safe position.
"""

from decimal import Decimal
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# TradingView posts webhook alerts from these four addresses only.
# https://www.tradingview.com/support/solutions/43000529348-how-to-configure-webhook-alerts/
TRADINGVIEW_SOURCE_IPS: frozenset[str] = frozenset(
    {
        "52.89.214.238",
        "34.212.75.30",
        "54.218.53.128",
        "52.32.178.7",
    }
)

# TradingView cancels any webhook request that takes longer than this.
# The ingress endpoint must persist the signal and return well inside it.
TRADINGVIEW_TIMEOUT_SECONDS: float = 3.0


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/strategy_manager"
    )

    # Safety switch. When true, no order is ever sent to a real exchange.
    # This defaults to true on purpose and must be disabled explicitly.
    dry_run: bool = True

    # Shared secret expected inside the TradingView alert JSON payload.
    # TradingView cannot sign its requests, so this plus the source-IP
    # allowlist is the whole authentication story for the webhook.
    webhook_secret: str = Field(default="")

    # The origin TradingView posts to, for example ``https://hook.example.com``:
    # the webhook's host, which is NOT the panel's (decision 5). It is DISPLAY
    # ONLY: the panel shows and copies the full webhook URL from it, and nothing
    # requests it. Empty means unset. A malformed value is never served and
    # never stops the process; ``log_webhook_origin`` logs one ERROR at startup
    # and the route answers null. There is deliberately no validator here: one
    # would fail at import, with a traceback and no alert, and a typo in a
    # display setting must not cost a signal (rule 3).
    webhook_public_origin: str = Field(default="")

    # Extra source addresses the webhook will accept, ON TOP of TradingView's
    # four. Empty by default, so a deployment that sets nothing behaves
    # exactly as before.
    #
    # It exists because a signal cannot be rehearsed otherwise: the alert has
    # to come from one of four fixed addresses, so nobody can send themselves
    # a test one, and the whole ingress path stays unexercised until a real
    # 4h candle closes.
    #
    # **Widening this is widening authentication.** The shared secret is still
    # required — an added address does not bypass it — but an address here is
    # one more place a request carrying a leaked secret would be accepted
    # from. Add a loopback for local rehearsal; do not add a proxy's address
    # to "make the tunnel work", because every request through a proxy carries
    # that address and the allowlist would then constrain nothing. A tunnel is
    # what ``behind_cloudflare_tunnel`` below is for.
    extra_webhook_source_ips: list[str] = Field(default_factory=list)

    # Whether this deployment sits behind a Cloudflare Tunnel. When it does,
    # the peer address is cloudflared's and the originating address arrives in
    # the ``CF-Connecting-IP`` header instead.
    #
    # A DECLARATION, never an autodetection. Cloudflare overwrites that header
    # on every request it forwards, so no client coming through the tunnel can
    # forge it — but nothing stops a client that reaches this port some other
    # way from sending one of its own. Inferring the tunnel from "is a CF
    # header present?" would trust the header on exactly the requests that did
    # not come through Cloudflare.
    #
    # Cloudflare should also be enforcing the same four addresses at the edge
    # with a WAF custom rule; this is the second copy of that judgement, on
    # the side of the tunnel that actually moves money.
    behind_cloudflare_tunnel: bool = False

    # Master key for envelope-encrypting exchange API credentials at rest.
    # 32 bytes, base64-encoded.
    master_encryption_key: str = Field(default="")

    # Secret of the HMAC that fingerprints an API key (account-uniqueness D2):
    # 32 bytes, base64-encoded, and NOT the master key, so rotating the master
    # key changes no fingerprint. Without a usable one no key is saved (D5).
    credential_fingerprint_key: str = Field(default="")

    # Pionex REST API. Spot lives under /api/v1/ and futures under /uapi/v1/
    # on this same host; they are separate base paths, not separate hosts.
    pionex_base_url: str = Field(default="https://api.pionex.com")

    # Read-only Pionex credentials, used by the balance reader only. These are
    # a development convenience: the per-account credentials that sign live
    # orders belong envelope-encrypted in the database (CLAUDE.md rule 8), not
    # in the environment.
    pionex_api_key: str = Field(default="")
    pionex_api_secret: str = Field(default="")

    # Pionex rejects a request whose timestamp is more than 20s off its clock,
    # so a read that outlives that window can never succeed on retry anyway.
    pionex_timeout_seconds: float = Field(default=10.0)

    # Bybit V5 REST API. Deliberately its OWN settings rather than a reuse of
    # the Pionex ones: two venues, two credentials, two base URLs, and one of
    # them is the only place this system can currently place a futures order.
    # Overwriting the Pionex values would also throw away the credential that
    # proved the live spot adapter works.
    #
    # ``api-testnet.bybit.com`` is a real, fully functional testnet — something
    # Pionex never offered. It is the difference between rehearsing a futures
    # order and only ever reasoning about one, so it is worth pointing at while
    # the adapter is being written.
    bybit_base_url: str = Field(default="https://api.bybit.com")

    # No Bybit key lives here (decision 18: ONE key per exchange). The single
    # envelope-encrypted vault credential signs every Bybit call, reads and
    # orders alike (CLAUDE.md rule 8). This used to be a second, read-only
    # `.env` pair standing alongside the vault, and no longer is; a leftover
    # `.env` value is harmlessly ignored (`model_config.extra = "ignore"`).
    bybit_timeout_seconds: float = Field(default=10.0)

    # Bybit rejects a request whose timestamp falls outside this window,
    # measured against its own clock. 5000ms is Bybit's own default and is
    # generous enough that clock skew, not latency, is what would break it.
    bybit_recv_window_ms: int = Field(default=5000)

    # Binance REST API. Two hosts, one signing scheme: USDⓈ-M futures lives on
    # fapi.binance.com, and spot plus the account-wide wallet endpoints live on
    # api.binance.com. Binance segregates wallets like Pionex, so a futures
    # pool reads only the USDⓈ-M futures wallet.
    binance_futures_base_url: str = Field(default="https://fapi.binance.com")
    binance_spot_base_url: str = Field(default="https://api.binance.com")

    # No Binance key lives here either (decision 18, same as Bybit above).
    # The single vault credential signs every Binance read AND order; the
    # `.env` read-only key this comment used to describe is retired, and a
    # leftover `.env` value is harmlessly ignored, same as Bybit's.
    binance_timeout_seconds: float = Field(default=10.0)

    # Binance rejects a timestamp 1000ms or more ahead of its clock, or older
    # than this window. 5000ms is Binance's own default; 60000ms its ceiling.
    binance_recv_window_ms: int = Field(default=5000)

    # OKX V5 REST API. ``www.okx.com`` is the host that knew the key; ``my.`` and
    # ``app.okx.com`` answered 50119 "API key doesn't exist" for it (probe OKX.1).
    # No OKX key lives here either: the vault holds it with its passphrase.
    okx_base_url: str = Field(default="https://www.okx.com")
    okx_timeout_seconds: float = Field(default=10.0)

    # BingX REST API (probe BX.1): one host serves perpetuals and the account.
    # No BingX key lives here: the vault holds it.
    bingx_base_url: str = Field(default="https://open-api.bingx.com")
    bingx_timeout_seconds: float = Field(default=10.0)

    # How long the API process keeps a venue's list of available pairs in memory
    # (decision 41). Long enough that opening the dialog and saving share one
    # read of a catalogue that takes seconds; short enough that a new listing
    # appears within minutes. A pair delisted less than this long ago is still
    # accepted, and one listed less than this long ago is refused until it
    # expires: both are bounded by this value. Nothing here is a credential.
    pair_catalogue_ttl_seconds: float = Field(default=300.0)

    # Who is signed in (multi-user design AD1). Every ``/api`` request carries
    # the Cloudflare Access assertion, and the API verifies it itself against
    # this team's published keys and this application's AUD tag. Neither value
    # is a credential: the team domain is public and the AUD tag only names the
    # application. ``access_team_domain`` may be written with or without
    # ``https://``. Both empty means Access is not configured.
    access_team_domain: str = Field(default="")
    access_aud: str = Field(default="")

    # The margin of free Access seats (paid-plans PP.1). Access admits
    # ``access_seat_limit`` seats and blocks a sign-in on a full count before it
    # reaches the app, so the ``access.seat_margin`` job frees the oldest
    # sign-ins until ``access_seat_margin`` are free. It reads and frees seats
    # through Cloudflare's API with a token holding "Access: Audit Logs" Read and
    # "Zero Trust: Seats" Edit. The token is a credential: never logged, never
    # printed. With no account or no token the job frees nothing and logs a
    # warning on every run.
    cloudflare_account_id: str = Field(default="")
    cloudflare_api_token: str = Field(default="")
    cloudflare_api_base_url: str = Field(default="https://api.cloudflare.com/client/v4")
    cloudflare_timeout_seconds: float = Field(default=15.0, gt=0)
    access_seat_limit: int = Field(default=50, ge=1)
    access_seat_margin: int = Field(default=2, ge=0)
    # Each plan's limits (paid-plans S3, D5): how many own strategies, and how many
    # subscriptions to other authors' strategies, a user keeps active at once. The
    # admin has no limit. Settings, so a limit that proves too tight or too loose
    # changes on the server without a release.
    plan_free_strategies: int = Field(default=2, ge=0)
    plan_free_subscriptions: int = Field(default=2, ge=0)
    plan_pro_strategies: int = Field(default=10, ge=0)
    plan_pro_subscriptions: int = Field(default=10, ge=0)
    plan_premium_strategies: int = Field(default=25, ge=0)
    plan_premium_subscriptions: int = Field(default=25, ge=0)
    # What each paid plan costs in USDT (paid-plans D12): Pro 10 a month, Premium 20,
    # each also sold by the year at the price of ten months. Settings, so a price
    # changes on the server without a release.
    plan_pro_month_price: Decimal = Field(default=Decimal("10"), gt=0)
    plan_pro_year_price: Decimal = Field(default=Decimal("100"), gt=0)
    plan_premium_month_price: Decimal = Field(default=Decimal("20"), gt=0)
    plan_premium_year_price: Decimal = Field(default=Decimal("200"), gt=0)
    # The extended public key of each network's deposit account (paid-plans D16, D21):
    # TRON at m/44'/195'/0', BNB Chain at m/44'/60'/0'. Public data, no private key.
    # Unset means the network is not offered.
    deposit_xpub_tron: str | None = None
    deposit_xpub_bsc: str | None = None
    # The keys of the services payments are read through (paid-plans D22): TronGrid for
    # TRON, NodeReal's MegaNode for BNB Chain. Neither is an exchange key, and neither is
    # sealed in the vault. NodeReal's travels in the URL path, TronGrid's in a header, so
    # neither value is ever logged or printed. A network is offered, and read, only when
    # both its extended key and its reader key are set.
    nodereal_api_key: str | None = None
    trongrid_api_key: str | None = None
    # How often ``deposit.scan`` reads both networks for payments. A payment waits for its
    # network's confirmations anyway, so a few minutes costs the user nothing.
    deposit_scan_interval_seconds: float = Field(default=300.0, gt=0)
    # How often ``plan.renewal`` looks for a plan to renew from the balance. It runs at the
    # plan's date, within one interval of it, and a renewal counts from the old date, so
    # the minutes between cost the user nothing (paid-plans D24).
    plan_renewal_interval_seconds: float = Field(default=300.0, gt=0)
    # Ten minutes: each sign-in takes a seat, so a margin of two lasts two
    # sign-ins, and one read a run is nothing against Cloudflare's rate limit.
    access_seat_margin_interval_seconds: float = Field(default=600.0, gt=0)

    # The admin is the user whose e-mail is this one, compared after folding
    # case. Computed on every request, never stored, so the admin is recovered by
    # editing ``.env``, never the database. Required: the API refuses to start
    # without it (``assert_identity_configured``).
    admin_email: str = Field(default="")

    # A fixed identity for local runs without Cloudflare (the Vite dev server,
    # the fixture review): every request is this user. Refused at startup
    # together with Access, and refused whenever ``DRY_RUN`` is false, so a
    # leftover line can never sign the internet in on a live deployment.
    dev_user_email: str = Field(default="")

    # Directory holding the built operator panel (the Vite ``dist`` output).
    #
    # EMPTY means the panel is not served at all, which is the default on
    # purpose: development has the Vite server, tests mount nothing, and a
    # production that has not finished the deploy prerequisites (a reverse proxy
    # scoped to the webhook, ``cloudflared``, a Cloudflare Access policy, a
    # frontend build) serves no UI. Setting it is the one switch
    # that makes this process serve a UI, so it is also checked at startup: a
    # directory without an ``index.html`` refuses to start rather than serving
    # 404s to the owner (``shared/infrastructure/spa.py``).
    panel_dist_dir: str = Field(default="")

    # How long a PENDING/SUBMITTED reservation stays inside "active" pool
    # availability before it is excluded and eligible for sweeping.
    reservation_ttl_seconds: int = Field(default=30)

    # How long the worker sleeps between polls when it finds no claimable job.
    #
    # This is a POLLING cadence and nothing else. It used to be handed to
    # ``SweepHandler`` as its scheduling interval too; see the setting below
    # for what that cost.
    worker_poll_interval_seconds: float = Field(default=2.0)

    # How many loops the worker runs beside its first one, each claiming only a
    # user's trading jobs (deliveries, their continuations and settles), so one
    # signal's subscribers are worked in parallel (tasks.md G.7). One user's jobs
    # still run one at a time and in order: the claim keeps them so, not the count.
    # Each loop holds about two connections (its claim and its handler's), so the
    # first loop and these four hold ten of the engine's default fifteen.
    worker_delivery_lanes: int = Field(default=4)

    # How often reservation.sweep gives expired reservations a terminal status.
    #
    # Bookkeeping cadence, not a correctness one: ``sum_active`` already
    # excludes reservations past ``expires_at``, so capital is released from
    # pool availability whether or not the sweep has run
    # (``expire_reservations.py``'s own docstring). What the sweep buys is that
    # an orphaned reservation stops being indistinguishable from one still
    # being worked on — an observability property, and 60s is fast enough for
    # a human reading the table.
    #
    # It exists as its OWN setting because it used to be
    # ``worker_poll_interval_seconds`` (2.0s) reused as a scheduling interval.
    # One poll of an empty queue is one cheap indexed SELECT; one sweep is a
    # job ROW, written and later marked DONE. At 2s that chain alone wrote
    # ~43,200 rows a day — 83% of everything this system enqueued — for
    # bookkeeping nothing waits on. At 60s it writes 1,440.
    reservation_sweep_interval_seconds: float = Field(default=60.0)

    # How long execution.settle waits before asking the exchange what an
    # order became. Long enough that a market order has normally been
    # published, short enough that a reservation is not left in limbo — and
    # the job retries anyway when fills are not there yet.
    execution_settle_delay_seconds: float = Field(default=2.0)

    # How often the balance.sync job refreshes pool_balance_snapshots.
    #
    # Raised from 15s to 60s (design.md § S3, on-demand refresh): the periodic
    # sync no longer has to catch a stale balance before an opening signal is
    # sized -- ``RefreshPoolBalance`` does that on demand, right before the
    # advisory lock, and the sync only has to keep the heartbeat alive for the
    # cases nothing signals on (a strategy that never trades, closing-only
    # traffic). It MUST stay under ``balance_snapshot_max_age_seconds`` below,
    # or a snapshot could go straight from fresh to UNAVAILABLE with no window
    # where an on-demand refresh failure could still fall back to it.
    balance_sync_interval_seconds: float = Field(default=60.0)

    # How old a snapshot may be before the allocation path refuses to size a
    # trade against it. Generous relative to the sync interval on purpose: a
    # couple of transient API failures should not halt trading, but a sync
    # chain that actually died must. Also the bound ``RefreshPoolBalance``
    # (design.md § S3) uses to decide FALLBACK vs UNAVAILABLE when the
    # on-demand refresh itself fails -- the same number, because both are
    # answering the same question: is the last known balance still trustworthy?
    balance_snapshot_max_age_seconds: float = Field(default=90.0)

    # How long ``RefreshPoolBalance`` waits for the on-demand, pre-allocation
    # balance read before giving up and falling back to the stored snapshot
    # (design.md § S3). Shorter than the venue client's own timeout on
    # purpose: a signal must not be held hostage by a socket that hangs past
    # the point where the fallback path would already have answered.
    balance_refresh_timeout_seconds: float = Field(default=3.0)

    # How long ``VenueNetPositionAdapter`` waits for the Existing-Position
    # Guard's divergent-branch venue read (design.md § S4) -- the last remote
    # call this guard makes, before the pool's advisory lock. ANY failure or
    # timeout degrades to AMBIGUOUS rather than raising, so this bound only
    # decides how long a divergent signal waits before that refusal, not
    # whether one happens.
    venue_net_position_timeout_seconds: float = Field(default=3.0)

    # The owner's number (2026-09-21): the longest an opening signal may be
    # delayed waiting for in-flight work on the same strategy/symbol to
    # settle before ``HoldingGuard`` gives up and abandons it with a WARNING
    # instead of retrying forever. Covers settlement plus a refresh retry; on
    # the owner's 4-hour bars that is under 5% of a candle. Reused unchanged
    # by the S5 continuation's own abandonment bound.
    delayed_open_max_signal_age_seconds: float = Field(default=600.0)

    # How long the S5 continuation (``signal.open_after_close``, design.md §
    # S5) waits, from an awaited close's ``created_at``, before abandoning
    # with an ERROR instead of polling forever for a close that never
    # settles. A close usually settles in seconds; this is the ceiling for
    # "the exchange never answered", not the expected wait.
    open_after_close_settle_timeout_seconds: float = Field(default=300.0)

    # How often the S5 continuation re-polls the database (never the venue)
    # to check whether every awaited close has settled (design.md § S5).
    # Deliberately NOT the failure backoff (30/60/120/240/480s, ``fail()``
    # above) -- a fill usually lands in ~2s, and the first backoff step alone
    # would hold a signal hostage for 30s after a fill that already landed.
    open_after_close_poll_interval_seconds: float = Field(default=5.0)

    # How long a close waits for its opening (``CloseAfterOpen``), from the opening
    # attempt's ``created_at``, polling every
    # ``open_after_close_poll_interval_seconds``, before it ends with an ERROR for a
    # human. It has to outlast the settle job (``execution_settle_delay_seconds`` plus
    # the four backoff waits, about 452 s by default), or the close gives up on an
    # opening that is still going to fill.
    close_after_open_timeout_seconds: float = Field(default=600.0)

    # How often reconciliation.scan compares each pool's venue-reported net
    # position against the ledger's.
    #
    # Measured, not guessed (Phase 0, scripts/measure_reconciliation_rate_limits.py,
    # run live against both venues on 2026-09-18): Binance's REQUEST_WEIGHT
    # ceiling, read back from /fapi/v1/exchangeInfo, is 2400/min; a
    # no-symbol /fapi/v3/positionRisk call costs 5 weight, the same as
    # balance.sync's own /fapi/v3/account. At this interval that is 10
    # weight/min against the 480 (20%) polling allowance — about 2%, nowhere
    # near binding. Bybit's /v5/position/list and /v5/account/wallet-balance
    # do not share a bucket either (X-Bapi-Limit-Status held at 49 across
    # three probe calls). The tightest rate-limit floor either venue implied
    # was 0.7s, so rate limits did not choose 30 — staleness tolerance and the
    # false-confirmation floor did: confirmation needs
    # reconciliation_confirmations consecutive scans, so detection latency is
    # roughly 2x this interval (~60s), and 30s keeps both scans well outside
    # any settlement window.
    reconciliation_scan_interval_seconds: float = Field(default=30.0)

    # How often ``protective_stop.watch`` reads every resting protective stop at the venue
    # (subscriber-safety SS.7). Shorter than the reconciliation scan on purpose: a fired
    # stop must be booked before two consecutive scans could confirm the position it closed
    # as a discrepancy, which is roughly twice ``reconciliation_scan_interval_seconds``.
    # *Assumption:* 30 seconds, the spec's own figure. One read per resting stop per tick,
    # against the 2400/min Binance weight ceiling measured above.
    protective_stop_watch_interval_seconds: float = Field(default=30.0)

    # How many consecutive scans must see the same discrepancy before it is
    # confirmed rather than dismissed as a transient read (e.g. a fill still
    # settling on the venue). Chosen in design, not measured like the
    # interval above: two catches a real drift within one extra scan while
    # refusing to confirm off a single noisy read.
    reconciliation_confirmations: int = Field(default=2)

    # How often ``reconciliation.prepare_booking`` sweeps still-open CONFIRMED
    # attributable discrepancies for a venue fill window to match against
    # (design.md § 1, § 10). It only fetches for a CONFIRMED row without a
    # pending proposal, so at this cadence the cost stays far below the
    # 2400/min ceiling ``reconciliation_scan_interval_seconds``'s own comment
    # already measured this pool against.
    reconciliation_booking_prepare_interval_seconds: int = Field(default=60)

    # Padding subtracted from a discrepancy's ``first_observed_at`` before it
    # becomes the venue fill fetch's window start (design.md § 9, "Fetch
    # window"). The live probe (``scripts/check_venue_fill_windows.py``,
    # tasks.md's "Probe results", 2026-09-23) measured clock skew of roughly
    # ±0.1s between host and both venues -- the pad instead covers the lag to
    # the first scan able to see the disagreement, not the skew itself. A pad
    # that is too small only yields fewer proposals: an unmatched fill sum
    # refuses with a WARNING rather than booking a wrong window.
    reconciliation_booking_prepare_window_pad_seconds: int = Field(default=300)

    # The longest fill-window span a fetch will request before refusing
    # rather than sending a truncated one (design.md § 9). Measured live
    # against both venues (tasks.md's "Probe results"): both accept 7 days
    # and refuse 8 (Bybit ``retCode=10001``, Binance ``code=-4165``).
    reconciliation_booking_prepare_max_span_seconds: int = Field(default=604800)

    # Page size for each venue fill-window request. 100 is Bybit's own
    # documented maximum (Binance allows up to 1000); capped to the tighter
    # of the two so one constant serves both readers through the shared
    # registry (design.md § 9).
    reconciliation_booking_prepare_page_limit: int = Field(default=100)

    # How many pages one fill-window fetch may turn before
    # ``VenueFillReadError`` is raised rather than silently truncating the
    # fill list -- a truncated fetch would under-book a close, which is worse
    # than no proposal at all (design.md § 9). 10 pages at 100/page bounds
    # one fetch to 1,000 fills.
    reconciliation_booking_prepare_max_pages: int = Field(default=10)

    # How long a PENDING booking proposal stays approvable before
    # ``ExpireBookingProposals`` marks it EXPIRED (design.md § 11). Not one
    # of the five venue-measured constants above -- this is a business
    # default (spec: "24h, configurable"), not a venue limit.
    reconciliation_booking_proposal_expiry_seconds: int = Field(default=86400)

    # Owner decision 66 (2026-10-16): venue closes are booked by the worker,
    # and what it cannot book reaches the owner.
    #
    # How long a CONFIRMED, attributable discrepancy may stay unbooked before
    # it counts as needing the owner (Q3, answered (a): 5 minutes -- five
    # prepare intervals). A deploy-time behaviour: the default is the safe
    # value, and zero or less is refused because it would announce every
    # discrepancy the moment it is confirmed.
    reconciliation_auto_booking_grace_seconds: int = Field(default=300, gt=0)

    # Manual-trading MT.5a (S6, owner approval L12): how long after it was CONFIRMED a
    # futures ``ATTRIBUTABLE_FULL_CLOSE`` (the venue flat, the ledger open) may stay unbooked by
    # real venue fills before the system closes the ledger's side itself, at the mark price of
    # the minute the flat venue was first seen (cause ``RECONCILED``). The hour leaves time for
    # fills that appear late. Never while a protective stop RESTS on the market. The admin is
    # told only if this path has not booked it 15 minutes after the grace. Zero or less is
    # refused: it would estimate a price for every close before a real fill could book it.
    reconciliation_reconciled_close_grace_seconds: int = Field(default=3600, gt=0)

    # How often the worker repeats the list of what still needs the owner
    # (Q4, answered (b): a daily reminder), timed from its last announcement
    # or reminder.
    reconciliation_needs_owner_reminder_seconds: int = Field(default=86400, gt=0)

    # --- Operator alerting --------------------------------------------------
    #
    # Every ERROR this process logs is forwarded to a Telegram chat. It exists
    # because the log was the only signal and nobody reads one that is quiet
    # 99% of the time: ``balance.sync`` was dead for three days in production,
    # warning on every retry, and the deployment stopped learning its own
    # capital while looking alive.
    #
    # OFF by default and turned on explicitly. When it is off the bridge is
    # never installed, so an existing deployment that sets nothing behaves
    # exactly as it did — and a half-configured one cannot start posting into
    # an empty chat id. Alerts fire regardless of DRY_RUN: this is about the
    # system's health, not about whether it is trading.
    alerts_enabled: bool = False

    # Bot token from @BotFather. A SECRET, and one that travels in the request
    # PATH rather than a header, so nothing may log the alerter's URL
    # (telegram_alerter.py). No default: a default would be a published
    # credential, and a default chat id would be somebody else's phone.
    telegram_bot_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")

    # How long one alert may spend on the wire. The drain task sends one at a
    # time, so this bounds how long a hung socket holds every later ERROR
    # behind it. Shorter than the venue clients' 10s on purpose: nothing
    # downstream waits on an alert, so there is no reason to be patient.
    alert_send_timeout_seconds: float = Field(default=5.0)

    # At most one alert per (logger, message template) per this window.
    #
    # 15 minutes is chosen against the retry chain above, not picked round: a
    # failing job waits 30 + 60 + 120 + 240 = 450s across its five attempts
    # and logs the same ERROR each time, so a window shorter than that sends
    # five alerts for one incident. The suppressed ones are counted and the
    # next alert for that key names the total, so nothing is lost — a channel
    # that floods is a channel whose owner learns to swipe it away, which is
    # the original defect with an extra step.
    alert_throttle_window_seconds: float = Field(default=900.0)

    # Names the deployment an alert came from, on the first line of every one.
    # Production and a developer's machine write to the SAME chat, so without
    # it a rehearsal reads exactly like an incident. Empty falls back to the
    # hostname, which is always better than nothing.
    alert_source: str = Field(default="")

    # --- Watchdog -----------------------------------------------------------
    #
    # How often ``watchdog.check`` asks the DATABASE whether this deployment is
    # still doing the things it is supposed to be doing. It exists because the
    # alert bridge above can only forward what this system SAYS, and the
    # three-day ``balance.sync`` outage (2026-09-18 to 2026-09-21) said nothing
    # at all: warnings, then a FAILED row, then silence, while the deployment
    # looked alive.
    #
    # It runs whether or not alerting is enabled -- it only logs, and delivery
    # is the bridge's problem.
    #
    # Five minutes, matching ``recurring_seed_interval_seconds`` deliberately.
    # The revival heals a dead chain on that cadence and only WARNs about it,
    # so a slower watchdog would keep arriving after the evidence of "nothing
    # was scheduled" had already been tidied away. At the same cadence the
    # FAILED-job window is seamless either way: each run reads from the
    # previous run's timestamp, so a chain that died and was revived between
    # two checks still shows up as the FAILED row it left behind.
    watchdog_interval_seconds: float = Field(default=300.0)

    # How old the newest balance snapshot for an enabled pool may be before the
    # watchdog calls it an incident.
    #
    # Ten times ``balance_sync_interval_seconds`` (60s), and a multiple of it on
    # purpose: a single missed cycle is not an incident -- a venue read can fail
    # or a sync can be slow, and the chain retries. A SUSTAINED gap is, and ten
    # consecutive missed syncs is not something a working chain does.
    #
    # Deliberately far above ``balance_snapshot_max_age_seconds`` (90s), which
    # answers a different question. That one is a TRADING bound: past it the
    # allocator refuses to size, which is a safe, self-correcting refusal that
    # a couple of transient failures can legitimately trigger. This one is an
    # OPERATOR bound: past it someone should be woken up. Setting them equal
    # would alert on every refusal, and a refusal is the system working.
    #
    # It also sits above the retry chain's own life (30 + 60 + 120 + 240 = 450s
    # of backoff across five attempts), so a chain that fails, retries and
    # recovers does not page anyone on its way back up.
    watchdog_snapshot_max_age_seconds: float = Field(default=600.0)

    # The dead-man's switch: a URL outside this deployment that is pinged after
    # a watchdog run that found NOTHING wrong, and after no other kind of run.
    #
    # It closes the one hole the watchdog cannot close from in here. Every check
    # it makes, and every ERROR the bridge forwards, needs the worker to still
    # be claiming jobs; if the process dies the checks stop and the silence is
    # indistinguishable from health again. An external service that escalates
    # when a ping stops arriving is driven by ABSENCE, which is the only signal
    # a dead process cannot suppress.
    #
    # Empty is OFF and nothing is ever sent. Provider-agnostic: healthchecks.io,
    # Better Stack, Cronitor and a self-hosted cron receiver all take a plain
    # request to an opaque URL.
    #
    # A SECRET, and one with no query string to strip — the token is in the
    # PATH. Nothing may log it, put it in a message or carry it into an alert;
    # anyone holding it can forge the heartbeat, which switches the monitoring
    # off without anything turning red.
    watchdog_heartbeat_url: str = Field(default="")

    # How long one ping may spend on the wire. Bounded tightly and deliberately:
    # nothing waits on a heartbeat, the next one is only a watchdog interval
    # away, and a hung socket here would hold a worker session open for its
    # whole duration. Matches ``alert_send_timeout_seconds`` for the same
    # reason it is short.
    watchdog_heartbeat_timeout_seconds: float = Field(default=5.0)

    # How long a finished (DONE) job row is kept before jobs.purge deletes it.
    #
    # The window is a debugging one, not a correctness one: nothing reads a
    # DONE row back. Idempotency lives on ``signals`` (ux_signals_idempotency),
    # and the recurring seeder deliberately ignores DONE. Seven days is long
    # enough that a Monday investigation still covers the weekend the incident
    # happened on.
    #
    # FAILED rows are NOT subject to this and are never deleted — a chain that
    # exhausted its retries leaves no other trace.
    job_retention_days: int = Field(default=7)

    # How long a failed job waits before the worker may claim it again, and the
    # ceiling that wait grows to: delay = min(base * 2 ** (attempts - 1), cap).
    #
    # These are the two numbers that decide how long a transient fault has to
    # last before it kills a self-scheduling chain, and the reason they exist is
    # that the answer used to be 27 seconds. On 2026-09-18 Bybit's clock ran
    # 5,112ms ahead of this host against a 5,000ms recv_window; ``fail()`` put
    # the job straight back to PENDING without touching ``run_after``, the
    # worker reclaimed it on the next poll, and five attempts were spent inside
    # half a minute. balance.sync went FAILED and stayed dead for 19 hours while
    # the clock that caused it had already corrected itself.
    #
    # With ``max_attempts=5`` there are four waits between the five attempts:
    # 30 + 60 + 120 + 240 = 450s, so a fault has to outlive roughly 7.5 minutes
    # of waiting — about 15.5 minutes of wall clock once the attempts
    # themselves are counted — before the chain dies. That is the whole point:
    # long enough to cover a clock step, an NTP correction or a venue's
    # maintenance window, short enough that a genuinely broken chain still ends
    # rather than retrying forever.
    #
    # The cap only binds a job with more attempts than the default five (the
    # fifth wait would be 480s, the sixth 960s), so raising ``max_attempts``
    # lengthens the chain's life without letting a single retry drift hours out.
    job_retry_backoff_base_seconds: float = Field(default=30.0)
    job_retry_backoff_max_seconds: float = Field(default=600.0)

    # How often the worker re-seeds the recurring chains while it runs.
    #
    # Seeding used to happen once, at startup. ``RecurringJobSeeder`` is the
    # only thing that revives a chain that exhausted its retries, so "restart
    # the worker" was the entire recovery procedure — and nothing restarts the
    # worker. That is the 19 hours.
    #
    # Five minutes, not the 2s claim-loop cadence: a re-seed takes an advisory
    # lock and scans ``jobs`` for a live row per chain, and a dead chain is an
    # hours-scale event, so a finer cadence buys nothing and pays for it on
    # every tick. Five minutes bounds the blind window at five minutes instead
    # of "until a human looks".
    recurring_seed_interval_seconds: float = Field(default=300.0)

    # How often jobs.purge deletes DONE rows past the retention window.
    #
    # Once a day, because retention is measured in days: a finer cadence only
    # scans the table more often to find the same rows, and the purge is the
    # one recurring job whose work does not exist until a day's worth of
    # history has accumulated.
    jobs_purge_interval_seconds: float = Field(default=86_400.0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
