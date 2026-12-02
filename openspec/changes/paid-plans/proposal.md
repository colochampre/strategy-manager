# Paid plans

## The problem

Every user has the same panel, free, with no limit on how many strategies they author or follow. The panel sits behind
Cloudflare Access, which on the free plan admits 50 people at a time (a "seat" each). Seat expiration frees a seat
after a month without a sign-in, for the whole organization at once; once the 50 are taken, every new sign-in is
blocked, paying or not (multi-user G.D.5). Nothing tells the admin how many seats are taken, nor by whom.

Paid plans are wanted, and a paying user must never be the one locked out (decided 2026-11-11: paying users keep
priority over free ones).

## Decided (2026-12-01)

- A margin of two free seats, and a count of the seats taken, free and paid, on `/users`.
- Three plans. Free: 2 own strategies and 2 subscriptions to someone else's (changed from 1 and 1 on 2026-12-02,
  tasks.md D5). Pro: up to 10 and 10. Premium: 25 and 25.
- A plan that lapses must not leave its strategies running for good: one payment would otherwise buy a strategy that
  runs for years. A grace period, then only as many active as the plan allows.
- Payment in USDT by on-chain transfer, on TRON and BNB Chain, verified by the system, never approved by hand.
- Every payment goes to a balance that does not refund.

## Proposed scope

1. **Seats.** A worker job keeps at least 2 seats free (a setting). When fewer are free, it frees the seat of the user
   whose last sign-in is oldest, free users before paying ones, through the seat API probed on 2026-11-11
   (`GET /accounts/{id}/access/users`, `PATCH /accounts/{id}/access/seats`; multi-user G.D.5). Access blocks a sign-in
   on a full count before it reaches the app, so the margin is kept ahead of time, never at the attempt. A freed user
   stays a user; they take a seat again on their next sign-in.
2. **The seat survey on `/users`.** Above the table, the seats taken out of 50 and the margin, with one pill per plan;
   on each row, the user's plan and whether they hold a seat. Prototyped first.
3. **Plans.** Free 2 + 2, Pro 10 + 10, Premium 25 + 25, each limit a setting: own strategies, and subscriptions to strategies other users
   author (a strategy's author trades it through their own subscription, which does not count). The limit is on what
   is ACTIVE, that is, what opens positions on a signal; an archived strategy counts for nothing. The admin has no
   limit. Prices: open.
4. **A plan that lapses.** It runs until a date. Paying extends it from that date, not from the day of payment, so
   paying late gains nothing. After the date, 7 days of grace in which everything keeps running, with a notice when
   it starts and a day before it ends; in it the user chooses what stays active. When the grace ends, whatever exceeds
   the plan is **out of plan**: it opens nothing new and its closes keep running, the way a suspended author's
   strategies do (public-site LS9), never `enabled = false`, whose sweep closes at market. It can be made active
   again only when the plan allows it. If the user chose nothing, the oldest stay active, strategies and
   subscriptions alike, up to the plan's limit. Subscribers of an out-of-plan strategy are notified, as they are of a
   suspended author's.
5. **Payment.** Every payment is credited to a USDT balance, which does not refund; a plan is drawn from it and what
   is left carries over. To pay, the user asks for a charge and gets an amount of their own, the plan's price with a
   tag in its last decimals (10.0137), unique among the open charges on both networks, valid for a limited time. The
   worker reads the transfers that reach the service's two addresses through each network's public explorer API, and
   credits one when:
   - the token is the network's official USDT contract, never one merely named USDT;
   - the network reports it final;
   - its amount carries an open charge's tag;
   - its hash was never credited before.
   An amount short of the price (an exchange's fee taken from it) is still credited, and the plan waits for the next
   payment; the tag survives a round fee. The sender's address proves nothing (an exchange sends from a wallet many
   share), and anyone can read the transfers an address receives, so a hash the user types could be someone else's.
   That is why the tag ties a transfer to its user. Each network is an adapter, so one can be turned off or another
   added on its own. USDT has 6 decimals on TRON and 18 on BNB Chain; a 4-decimal tag fits both.
6. **The guide and the terms.** The guide explains choosing the network, copying the exact address and checking the
   amount that arrives, which exchanges show before confirming; and what happens if less arrives. The terms say the
   balance is not refunded. The privacy policy names what a payment stores (the plan, the balance, the transfers'
   hashes and amounts), and its version is bumped.

## Open

- The prices of Pro and Premium, and whether each is also sold by the year at less than twelve months. A yearly
  payment fits "a plan until a date" as it is: it extends the plan by twelve months instead of one.
- Whether a deposit whose tag a fee broke may be credited by a written rule (for example, the only open charge in its
  time window), or waits for the admin.
- For the lawyer: a balance that does not refund, against the consumer's right to withdraw from a contract made at a
  distance; and whether receiving USDT for the service changes anything in LQ1.
