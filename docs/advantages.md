# What Strategy Manager offers

The reasons to use Strategy Manager rather than the alternatives it replaces. Each one states what it compares
against, so it can be checked again when a price or a competitor's rule changes.

## Capital is shared, not locked per strategy

A Pionex signal bot locks a fixed share of the account for its own use. With several strategies signalling at
different times, each one can only trade with its own share while the rest of the account sits idle. Here every
strategy competes for up to 100% of the capital that is available when its signal arrives (see `CLAUDE.md`, "The
problem this solves").

## Subscribing needs no TradingView plan

A strategy's signals come from its author's TradingView alerts. A subscriber only follows them, so they need no
TradingView account of their own. Writing a strategy does need one: TradingView sends webhook alerts only from its
paid plans, the cheapest being Essential. TradingView's pricing page, read on 2026-12-03 outside any sale, in USD a
month (its prices change, so read the page again before quoting a figure):

| Plan | Billed monthly | Billed yearly |
| --- | --- | --- |
| Essential | 14.95 | 12.95 |
| Plus | 34.95 | 29.95 |
| Premium | 69.95 | 59.95 |
| Ultimate | 239.95 | 199.95 |

- **Pro costs less than that plan.** At 10 USDT a month, a subscriber on Pro follows up to 10 authors' strategies
  for less than an author pays TradingView to run any. By the year it is 100 USDT, about 8.33 a month, against
  Essential's 12.95 billed yearly.
- **Premium costs less per strategy.** At 20 USDT a month (200 by the year) it allows 25 own strategies and 25
  subscriptions: twice Pro's price for two and a half times its limits, 0.40 USDT a month for each against Pro's 0.50.
- **Free reaches users who cannot pay.** An author who already pays TradingView can share strategies that a Free user
  follows at no cost: Free allows 2 subscriptions to other authors' strategies.

## Still to write

- **The equity curve against Pionex's bucket bots.** Compare the curve shared capital can produce with the one the
  same strategies produce when each is locked to a fixed percentage of the pool, as Pionex's bots are. The comparison
  should use the same signals on both sides, so the only difference is how capital is assigned.
