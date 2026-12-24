# Roadmap

InvestApp grows in three capability tiers. Each tier builds on the one below and can be
used on its own.

Last reviewed: 22 December 2026 (sources online). See [Source review](#source-review-22-december-2026) and [Open-source review](open-source-review.md).

| Tier | What it adds | Status |
|---|---|---|
| 1. Search and monitor | Catalog, ranking, watchlist, portfolio, alerts | Shipped (v1.0) |
| 2. AI decision support | Fundamentals, quant signals, AI analysts, deep dives, portfolio assessment | Phases A, B and B2 built; Phase C (scorecard, deep dive) built |
| 3. Execution and guardrails | Automation levels, budget, loss caps, locks, broker connection | Built on simulated money; no broker connected |

Design for tiers 2 and 3: [AI analysis tier design](superpowers/specs/2026-10-29-ai-analysis-tier-design.md).

## Next, in order

Pull requests 1 to 5 finished the scorecard, the deep dive, the Yahoo fallback and the parts of phone-only use that need no host.

1. **Upkeep.** Small checks before building more on top:
   - Run the weekly AI batch and one deep dive against the real API. Check the actual cost, and how many replies are cut off or unreadable. Persona replies are limited to 1,600 tokens, which also has to cover the model's thinking.
   - Compare Claude Opus 5.6 and Sonnet 5.6 with the 5.5 models on the same assets: cost per job and quality. Both are supported, and prices are now looked up (built).
2. **Improvements from other open-source projects** (proposed order; details, sources and licences in the [open-source review](open-source-review.md)):
   - Full ETF holdings, for the true weight of each company and the overlap between ETFs.
   - A range around each hit rate on the scorecard, so a lucky streak is not read as skill.
   - Checks on earnings quality, and on how much growth the price already assumes (built, for companies other than banks, insurers and property).
   - Alerts when a condition that would change the deep dive's verdict is met.
   - Splitting new money towards the parts of the portfolio below target (built).
   - A record of buys, sells and dividends (built), for true returns over time. Tier 3 needs it too.
3. **Gaps found by using the app as a new investor** (22 December 2026, compared with Ghostfolio, Wealthfolio and getquin; proposed order):
   - First start: search, ticker recognition and prices work without setup (built).
   - Mark ETFs that EU residents cannot buy, such as US ETFs without an EU information sheet (built). Later: suggest the European ETF on the same index.
   - The record of buys, sells and dividends above, moved up, with "buy more", "sell" and "edit" (built).
   - The true return against a world index, and dividend income, from that record (built).
   - A savings goal, and whether you are on track (built).
   - Phone notifications from the installed web app. They need an HTTPS address, so they wait for hosting. No native app: each person would still need their own InvestApp server.
   - Search by ISIN with a choice of exchange, over about 126,000 shares, ETFs and funds (built).
   - Single bonds by ISIN, such as BTPs, with prices typed in by hand (built). Automatic prices need a paid source, because no free one with terms that allow this use was found. Bonds traded only outside Italy can be added by hand.
   - Found on 24 December 2026 by going through every page as a new investor in Italy, not built (proposed order):
     - Rank the listing on the person's own exchange first. The ranking can put a London listing in dollars above the same fund in Milan.
     - Record a dividend by typing it to the Assistant.
     - A message when a price passes a level the person sets.
     - Leave a fund's yearly distribution out of "Biggest moves today", where it looks like a fall.
     - Show London prices in pounds everywhere; the ranking still shows some in pence.
     - A limit for one named sector or region, set by typing.
4. **Hosting for phone-only use** (U3). On hold until the owner picks a host. Before choosing a cloud server, test Yahoo from it: the one tried in the source review was refused. iShares reportedly refuses cloud servers too, which would affect full ETF holdings.
5. **Assistant mode**, one pull request per step:
   - Done: guided setup, typed requests by rules, a change log with Undo.
   - Done: practice trades on request in the conversation, through the trading rules. One automation level now decides both trades and whether changes to records ask first.
   - Done: conversation with an AI about strategies and products, with a small set of functions so each message stays cheap. Typed amounts are replaced by labels before a cloud AI sees them; web results carry a link and a date.
   - Done: voice in browsers that support it; the asset heard is matched to the catalog and shown for a check, and a spoken request always asks first.
   - Done: import from screenshots, read in the browser on the person's own device, for brokers without a CSV file.
   - Done: import from a pasted list or a broker's CSV file; a file of trades is recorded trade by trade, and importing a newer file adds only what is new. Its fees and dividends are recorded too. Not read yet: share splits, taxes on sales, charges that belong to no asset.
   - Done: check-up of the records, a weekly message about anything new, and reminders, by email or Telegram.
   - Suggestions from the portfolio, markets and news come from the conversation, on request. A regular AI message is left out for now, as each one costs money.
   - Done: a connection (MCP) for other AI assistants, off by default, never returning amounts. It works for assistants that can send a key, such as Claude Code. Web and phone assistants that need a sign-in page (OAuth) and an HTTPS address wait for hosting.
6. **New look.** Done: every page redesigned, light and dark, portfolio value over time, pages that open without waiting for Yahoo. Keep new screens to the rules under "Look" in `CLAUDE.md`.

7. **Easier Windows install.** Done: an installer with its own Python inside, attached to each new release by itself. Next: a signature, so that Windows stops warning. For a private person in the EU the free way is the Microsoft Store, which signs the app itself but needs another package format (MSIX). [SignPath Foundation](https://signpath.org/terms) excludes projects that also sell commercial licences, and [Microsoft's signing service](https://learn.microsoft.com/windows/apps/package-and-deploy/code-signing-options) accepts individuals only from the USA and Canada.
8. **Being found.** Done: README for newcomers, guide, screenshots, and an [online demo](demo.md) that runs the real app in the visitor's browser with invented data, without a server. Next: a new release (the only one, v1.0.0, lacks everything since September), then sharing it once the owner has used it at home.

**Owner's choice still open:** the always-on host for U3 (a home box or a cloud server).

## Tier 1 — Search and monitor (shipped)

- **Phase 0, foundation:** product brief, codebase, models and service boundaries, SQLite runtime and worker loop.
- **Phase 1, profile and fit engine:** onboarding questionnaire, saved profile, target allocation summaries, explainable fit factors.
- **Phase 2, discovery and market data:** provider interfaces, live market data, normalized candidates, watchlists.
- **Phase 3, recommendations:** profile-fit scoring, ranking by role and conviction, rationale and portfolio roles.
- **Phase 4, monitoring and alerts:** scheduled refresh jobs, score changes and market events, email and Telegram alerts.

## Tier 2 — AI decision support

Increments from the design (§15). Each ships on its own and is useful alone.

### Phase A — Foundations · [plan](superpowers/plans/2026-10-29-ai-tier-phase-a-foundations.md) · done

- **0. Base-currency conversion:** portfolio values converted to the profile's base currency; fixes multi-currency weights.
- **1. Fundamentals and quant signals:** Yahoo fundamentals for US, EU and emerging-market stocks and ETFs, with data gaps listed; free momentum, quality and value signals in the fast ranking.
- **2. AI client, privacy rule, budget:** Anthropic and local-model client; monthly cap ($90 default) with tier shares; cloud payloads never carry amounts.

### Phase B — Analysis and sizing · [plan](superpowers/plans/2026-10-30-ai-tier-phase-b-analysis-sizing.md) · done

- **3. Persona analysts and ETF look-through:** three investor personas for stocks, a holdings-based analyst for ETFs, weekly run (cached; half-price Batch API since B2) on holdings, watchlist and pinned segments; append-only decision log.
- **4. Segment report and sizing:** "Analyse this segment" in the Markets Explorer; comparison table; suggested amounts from the profile budget within the balanced caps (stock 5%, sector/theme ETF or fund 15%, sector 30%, region 75%).
- **4a. Portfolio assessment:** whole-portfolio diagnosis against profile and market; AI-proposed caps (tightening applies, loosening needs approval; outer bounds set by the user only); rebalancing ideas.

### B2 — Deferred items and phone · [plan](superpowers/plans/2026-10-31-ai-tier-b2-deferred-and-phone.md) · done

- Batch API for the weekly analysis, AI-written ETF thesis, per-region and per-sector caps, cost basis at the purchase-date exchange rate.
- Phone layout with a bottom tab bar. Next (U3, [plan](superpowers/plans/2026-12-22-u3-phone-only-use.md)): use the app from the phone alone. Login, home-screen install, Docker and backup fixes are built; the host choice is on hold until the user wants to deploy.

### Phase C — Scorecard and deep dive · [plan](superpowers/plans/2026-12-22-ai-tier-phase-c-scorecard-deep-dive.md) · done

- **6. Scorecard (done):** AI views graded nightly at their horizon against regional benchmarks; hit rate and excess return per source on the System page. Follow-ups, such as early results at 21 and 63 trading days, are in the plan.
- **5. Deep dive (done, not yet tried with a real AI provider):** a debate about one asset inside InvestApp (a case for, a case against, a decision), on demand with a cost confirmation. It replaces the planned TradingAgents extra, whose current version is no longer a Python library; the alternatives are in the plan.

### Later in tier 2

- **European company filings:** `filings.xbrl.org` (free) as a second source for annual figures, if Yahoo gaps show up. SEC EDGAR stays the fallback for US filers.
- **Fund analysis from KID documents:** moved back. The EU is changing the document, and machine-readable copies are planned from 2028.
- **Paid data key:** not needed now. EODHD is the first candidate if the free sources fall short.

## Tier 3 — Execution and guardrails

**Built on simulated money** ([design and threat model](superpowers/specs/2026-12-22-automated-trading-design.md)): five automation levels, a trading budget, loss caps, locked assets and cash, a pause button, a log that cannot be edited, and a simulated broker. The assistant can only request trades; one checkpoint decides. **Practice portfolios** test strategies with pretend money, run by the user, the AI, or both, with a record of who did what and a comparison with a world index. Dividends and splits are counted. An **experiment** limits one to a chosen list of companies for 3, 6 or 12 months, compares it with holding the list and with a simple rule, and scores the AI's forecasts; the AI can look every week or every four weeks by itself.

Next: let the assistant request trades, a first experiment with a real AI provider, alert on each trade and pause, and a second price source. A real broker and real money wait for the owner's decision.

The original outline, for what is still to come:

- Broker interface: paper broker first (done, as practice portfolios), then Interactive Brokers via `ib_async` 3.x (needs TWS or IB Gateway 10.51 or later). First compare it with [Interactive Brokers' own AI connection](open-source-review.md#for-tier-3-trading), where the client approves each order.
- Cash balance managed in the app, synced from the broker; sizing switches to it.
- Policy engine between agents and broker: order, position, daily-loss and turnover limits, allowed universe, kill switch, live trading off by default, every decision logged. Ideas to borrow from ai-hedge-fund's paper mode: a tamper-evident (hash-chained) ledger, ticks that are safe to repeat, and a halt on any failure. The rules can start from guardrail-trader (MIT); see the [open-source review](open-source-review.md#for-tier-3-trading).
- Staged autonomy: suggest → approve each order → automatic on paper → automatic with a small real budget, with promotion based on the scorecard.
- Agents that see the real portfolio use a local model when available; otherwise the percentages-only rule. Tier 3 gets its own share of the AI budget.

## Other

- **Small multi-user support:** authentication, separate profiles and watchlists, per-user notification preferences, deployment for a shared family app.

## Source review (22 December 2026)

"Checked" means read on the project's or publisher's own pages or package index, unless noted. InvestApp's own live checks were run the same day from one cloud server: price history, FRED and SEC EDGAR worked. Yahoo refused the login token ("crumb") with "Too Many Requests", so batched quotes and fundamentals returned nothing. That may be specific to that address; it was not checked from a home connection.

### Sources already in the plans

| Source | What changed | Decision |
|---|---|---|
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) (Apache-2.0) | [1.0.0 on 24 November](https://raw.githubusercontent.com/TauricResearch/TradingAgents/main/CHANGELOG.md) replaced the Python library with a TypeScript terminal program; latest is 1.0.3 (13 December). [Filings, statements and news need a Tauric key](https://github.com/TauricResearch/TradingAgents#models). The last Python release found is [0.7.1](https://github.com/TauricResearch/TradingAgents/releases) (27 October) | **Change:** dropped as a dependency; InvestApp has its own deep dive. Consider its scoring rule: enter at the first close after the decision |
| [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) (MIT) | Version 2.7.2 has a [paper-trading mode with a hash-chained ledger and kill switch](https://github.com/virattt/ai-hedge-fund/blob/main/ROADMAP.md). A live broker is still planned | **Keep** as a source of ideas, now also for tier 3 |
| [ib_async](https://ib-api-reloaded.github.io/ib_async/changelog.html) (BSD-2) | 3.0.0 (2 December) and 3.1.0 (7 December) break older code: decimal prices, no fundamentals, TWS or IB Gateway 10.51+ | **Keep** for tier 3; plan on `>=3.1,<4` |
| Yahoo Finance (unofficial) | Other projects report "Invalid Crumb" refusals on company data: [one in October](https://github.com/leonarduk/allotmint/issues/9323), and [about 30% of tickers in a December run](https://github.com/wfcnub/stockhub/issues/73). In our own check from a cloud server, the crumb request itself got a 429. InvestApp reports refusals and falls back to the chart endpoint for prices; fundamentals have no fallback. [yfinance 1.9.0](https://pypi.org/project/yfinance/) (17 December) is actively maintained and useful as an early warning | **Keep**, with visible failure counts. It remains the largest single dependency |
| [SEC EDGAR](https://www.sec.gov/os/accessing-edgar-data) | No change found: 10 requests per second, and a declared user agent. [edgartools](https://pypi.org/project/edgartools/) (MIT, 6.7.0) is an option if direct calls become awkward | **Keep** as US fallback |
| FRED | An [API version 2](https://news.research.stlouisfed.org/2025/11/fred-launches-new-version-of-api/) needs a key. No notice found that the keyless CSV download used here is ending | **Keep** the CSV |
| UCITS KID documents | On 12 November the European Parliament [approved a new KID format](https://www.arthurcox.com/insights/eu-retail-investment-strategy-parliament-rejects-directive-but-approves-priips-reforms/) with a summary page and machine-readable data. It still needs Council adoption; most changes apply 30 months after it enters into force. Submission to the EU's central database starts 10 January 2028 | **Move back.** A parser for today's PDF would need rework |
| Claude models | Opus 5.6 and Sonnet 5.6 are out at the same prices as 5.5. The 5.5 models are still active | **Both supported, and now the defaults**; prices are read from Anthropic's page. Compare on real jobs |

### New candidates

| Source | What it offers | Decision |
|---|---|---|
| [filings.xbrl.org](https://filings.xbrl.org/docs/api) | Free API for European and UK annual reports as structured data. [Germany and Ireland are not reliably covered, and filings can appear late](https://filings.xbrl.org/docs/about) | **Add** as the European fallback for annual figures |
| [ESAP](https://www.esma.europa.eu/node/223341), the EU's central database | Company and fund documents in one place; public from July 2027 | **Watch**; review again in mid-2027 |
| [EODHD](https://eodhd.com/pricing) | Fundamentals for stocks, ETFs and funds worldwide at $59.99 a month | **Wait**; first choice if a paid source is needed. Test the owner's markets first |
| [Financial Modeling Prep](https://site.financialmodelingprep.com/api/pricing-md) | ETF holdings and full market coverage only on the $139-a-month plan | **Skip**; EODHD costs less for this use |
| justETF scrapers, such as [justetf-scraping](https://www.github.com/druzsan/justetf-scraping) | Broad UCITS ETF data | **Skip.** [justETF's terms](https://justETF.com/documents/justETF_general_terms_and_conditions.pdf) (clause 3.1) rule out programs for automated price lookups. Links stay links |
| [etf-scraper](https://pypi.org/project/etf-scraper/) (MIT) | ETF holdings from four issuers. Last release March 2025, no mention of UCITS funds | **Skip** |

### What the research says about grading AI views

- [A 2026 study](https://arxiv.org/html/2505.07078v5) of LLM timing strategies found their reported advantage shrinks a lot over more stocks and longer periods.
- [A live test of one multi-agent system](https://arxiv.org/html/2604.17327) beat its benchmark on S&P 500 stocks over 19 months, but the S&P 100 result over 35 months was not statistically significant.
- For InvestApp: grade only views logged live, show the number of views next to every rate, and do not promote an agent to tier 3 on a short run of results.
