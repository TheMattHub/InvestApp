# Automated trading (tier 3): design and threat model

Date: 2026-12-22 · Status: first version built on simulated money · The owner has not decided on real money or a broker

## What the owner asked for

Tiers of automation, because not everyone will trust full autonomy. A limited budget and capped losses for
automated trading. Assets and cash that can be locked so the AI cannot use them, done very securely.

## Principles

1. **Rules live in code, not in a prompt.** The AI can only *ask* for a trade. One checkpoint decides, and
   anything it does not recognise, cannot price or cannot verify is refused.
2. **The AI has no function that loosens anything.** It can ask, look up its own request, and pause trading.
3. **Tightening is instant, loosening needs the trading password.** This password is separate from the login, is
   typed only on the Trading page and is stored only as a scrypt hash.
4. **Every request is untrusted**, whether it started with the user, a news item or a scheduled job.
5. **Simulated only.** The checkpoint refuses any broker marked as live. Changing that is a code change that
   needs the owner's decision.

## Levels

One set of levels for the whole assistant.

| Level | Edits to the app's records | Trades |
|---|---|---|
| 1 Advice only | ask | no trade requests |
| 2 Ask first (default) | ask | each one is confirmed |
| 3 Records at once | at once, with Undo | each one is confirmed |
| 4 Small trades automatic | at once, with Undo | up to a size the user sets; larger ones ask |
| 5 Full automatic | at once, with Undo | everything inside the budget and limits; the rest asks |

Simulated or real money is a property of the account, not a level.

## What automated trades may use

- **Trading budget.** Automated buys may tie up at most this much. Losses use it up; gains do not raise it.
- **Only its own shares.** Automation may sell what it bought with the budget. Selling anything else the user owns
  always asks, even at level 5.
- **Limits on automation:** size of one trade, money in one asset, traded value per day, trades per day. A trade
  over one of these waits for the user.
- **Loss caps**, per day and in total, counting realised and unrealised results and fees. When one is reached, all
  trading pauses and waiting requests are cancelled. Nothing is sold: forced selling at a bad moment is the user's
  call. Only the user can end the pause.
- **Assets the user's brokers may not sell them** (US ETFs for EU residents, `not_sold_to`): the AI may not buy them.
- **Locks** on an asset, a kind of asset (stocks, ETFs, bonds, funds) or an amount of cash. A locked asset cannot
  be bought or sold at any level, not even by approving a request; it must be unlocked first. An asset lock also
  covers the same ISIN or name listed on another exchange.

Limits are in the currency chosen when the account is set up. Changing the profile's base currency later does not
change them.

## Practice portfolios

Pretend money at real prices, for testing strategies. Each is one simulated account, started from any amount, from
a copy of the real holdings, or both, and run by the user, the AI, or both together. Up to ten side by side.

- **The AI trades only where the user lets it.** That list is part of the settings in the log. Adding a portfolio at
  an automatic level needs the trading password. The level, limits and locks are shared; the budget, daily counts
  and loss caps are counted for each portfolio separately. A cap reached in one pauses the AI in all.
- **The user's own trades** skip the level, limits, locks and pause, which bind the AI. They still pass the checks on
  asset, price, cash and shares. A doubtful price (market closed, a big jump) is shown before confirming. The user
  sees a review first, and must look again if the price moved over 2%.
- **Who did it** is stored with each fill in the log: the user, the AI by itself, or the AI with the user's approval.
  "What each did" compares today's value with not having made those trades, so the parts add up to the result.
- **Comparison:** percent since each portfolio's own first day, against an ETF on world stocks (`SWDA.L`) over the same
  days, in the portfolio's currency. Values are stored hourly, one per day kept.
- **The AI's turn** (`services/practice_ai.py`): on request, or regularly if turned on, with the cost shown first, one AI call sees percentages
  only and proposes up to five trades, which go through `request_trade` like any other. A copy of the real holdings
  carries real weights, so a cloud AI sees it only when weight sharing is on.
- **Dividends and share splits** (`payouts.py`) come from Yahoo and are logged as `payout` entries: a dividend as
  pretend cash before tax on its ex-day, for the shares held then, and a split as the new number of shares. A price
  jump above 20% looks for a split first, so a split does not read as a loss and pause trading.
- **Not covered:** taxes, and a company that is taken over or leaves the exchange (it keeps its last price).

### Experiments

An experiment is a practice portfolio with a fixed list of 4 to 20 companies and a last day (3, 6 or 12 months). It
answers "does the research pay?", for the AI, the user or both.

- **The list and the last day never change.** The checkpoint refuses any other asset, and any trade after the last day.
  The result is then frozen and the AI loses its access, so an ended experiment can't trip a loss cap.
- **Rivals without research**, at the same costs: equal parts of the whole list, bought once; and a simple rule, the half
  that rose most over six months, chosen again at the first session of each month. 1,000 random picks of half the list
  show how far apart results get by luck alone.
- **Forecasts:** every four weeks the AI gives the chance that each company beats the list's average, for all of them or
  none. The odds enter the log before any of its trades, cannot be edited, and are settled from prices four weeks later.
  They are scored against a coin (squared error) and by side against the simple rule. Few rounds prove little, and
  the page says so.
- **Regular looks:** off until the user turns them on, with the cost shown first: every week or every four weeks, only
  while InvestApp runs, within the AI budget, and only when at least half of the companies have fresh prices. The level
  still decides whether a trade waits; the user gets an alert when one does.
- **Headlines are in the prompt**, although anyone can write one. A misleading headline can at most cause a poor trade
  with pretend money in a company the user listed, so these requests don't ask first because of it. This must be
  decided again before any real money: there, a request made after reading outside text has to wait for the user.

The older `virtual_portfolios` tables (API only) are fixed lists without cash or trades, so they were not a base.

## Path of an order

```
AI ── request_trade ──▶ checkpoint ──▶ refused
                            ├────────▶ waiting ── user approves ──▶ checkpoint again ─┐
                            └────────▶ sending ◀──────────────────────────────────────┘
                                          └──▶ broker ──▶ filled / failed / still unclear
```

- The app fetches the price itself. A price or size claimed by the AI has no effect on value checks.
- Checking and reserving happen in one exclusive database transaction. Two simultaneous orders cannot both
  use the same money.
- `sending` is stored before the broker is called, and the order id is also the broker's id. After a crash the app
  asks the broker what happened. It never sends an order twice. If the answer stays unclear, trading pauses.
- Every order carries a price limit 0.5% from the checked price.
- An approval names a fingerprint of what the user saw. If the price moved over 2%, the request shows the new
  price and must be approved again. Requests expire after 24 hours.

## Log

Settings, decisions, fills and pauses go to one table. Database triggers refuse edits and deletions, and every row
holds a hash of the row before it. Limits, locks and results are *read from this log*, so changing them behind
the app's back breaks the chain, and a broken chain stops all trading.

## Threat model

| Threat | Defence | What remains |
|---|---|---|
| Hijacked prompt or invented news ([a 2026 study](https://arxiv.org/pdf/2610.26438) flipped agents far more often with invented news than with direct instructions) | The AI chooses only asset, side, size and reason. Budget, limits, locks and loss caps bound the damage. Only assets in the active, verified list; no leveraged or inverse products | Inside the budget, a deceived AI can still make bad trades. Text filters cannot fix this, so the budget is the real protection |
| AI tries to loosen its limits | No such function; password needed; a test fails when other modules import the user-only part | Code running inside the app could write to the database directly. Never give the AI a code or SQL tool |
| AI persuades the user to approve | The approval shows the app's own name, ISIN, price and total; the AI's reason is marked as such | The user can still approve a bad idea |
| Wrong or old price | Refused when over 30 minutes old, in an unexpected currency or 50% away from the last close; asks when 10% away. Pence and cents are converted | Yahoo is the only source. A second one is needed before real money |
| Repeated or simultaneous orders | Request id, exclusive transaction, 10-minute repeat block, daily counts | |
| Restart halfway | `sending` stored first, broker asked afterwards | |
| Loss cap reached between checks | Checked at each request and every 5 minutes | Prices can jump past a cap: it limits losses, it does not guarantee a maximum |
| Many small losing trades | Daily count and value limits; reversing a trade within 24 hours asks | |
| Flood of requests to tire the user | At most 10 waiting | |
| Someone else at the screen | Login, trading password, 10 wrong attempts per 5 minutes | The first person to set the password owns it. On a shared machine, set the login too |
| Someone with access to the database file | Broken chain stops trading | Someone who can rewrite the whole file can also recompute the chain. Real money would need a copy of the latest hash kept elsewhere |
| Restored old backup | The password hash is not in backups; setting a new one drops the level to 3 or lower | An older log also has older limits: check them after a restore |

Forgotten password: `investapp trading-reset` on the machine itself removes it, lowers the level to Ask first and
pauses trading. Locks and limits stay.

## Modules (`services/trading/`)

- `agent.py`: everything the assistant may import.
- `checkpoint.py`: the rules, as a pure function without network or database.
- `engine.py`: life of an order, loss check, recovery.
- `controls.py`: level, limits and locks. User-only.
- `practice.py`: practice portfolios and their results. User-only, except what `agent.py` passes on.
- `ledger.py`: the log. `broker.py`: broker interface and simulated broker. `prices.py`: prices with their time.

Simulated fills live in their own book and never touch the user's real holdings. A future real broker would record
each fill through the transactions record.

## Connecting a real broker later

| | Interactive Brokers' AI connection | `ib_async` |
|---|---|---|
| How it works | The AI platform connects to IBKR directly | InvestApp talks to IBKR's own program (TWS or Gateway) |
| Does our checkpoint apply? | **No**, if the AI is connected directly. InvestApp's locks and budget would not count | Yes, on every order |
| Approval | ["Review & Approve"](https://www.interactivebrokers.com/support/faq/content/1437187133): the client submits each order at IBKR | InvestApp's |
| Without approval | A separate funded partition with its own order size, rate and value limits; live accounts only | InvestApp's levels |
| Paper account | Review & Approve only | Yes |
| Upkeep | None | Gateway must run and stay signed in |

Each broker adapter declares what it can do: whether it is live, takes orders at all (a file import or read-only
connection does not) and allows trades without a person. The checkpoint reads these. A real adapter also needs
things the simulated one does not: a "sent, waiting for the broker" state, because sending is not a fill; partial
fills; its own rate limits; separate credentials for paper and live; and a pause when the connection drops.

Recommendation: `ib_async` against an IBKR paper account as the first real connection, because it keeps every order
behind the checkpoint. IBKR's partition is a good second wall: the broker itself then enforces the budget. Whether
an outside app like InvestApp may connect to it is not stated in IBKR's documentation, so ask IBKR.

Before any real money: the owner's decision, a second price source, a track record on simulated money, the log's
latest hash kept outside the database, and alerts for each trade. If InvestApp were offered to others as a service,
automatic trading could count as portfolio management under EU rules; that needs legal advice.
