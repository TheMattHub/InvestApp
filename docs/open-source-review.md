# Open-source review: what to borrow (22 December 2026)

For each roadmap idea: how the project it came from has changed, whether something better exists now, and what InvestApp can take. It adds to the data-source review in the [roadmap](roadmap.md#source-review-22-december-2026).

**How it was checked.** Licences were read in each repository. For the projects under "Borrow", the relevant source files or documentation were read, but nothing was installed or run. Most of these projects are weeks or months old and little used, and several showed no GitHub stars when checked. So the default is to copy small, tested pieces, not to depend on them.

**Licence rule.** InvestApp is public under the AGPL-3.0, and its owner wants to be able to sell commercial licences too. Code under MIT, BSD, ISC or Apache-2.0 can be copied with its notice added to `THIRD_PARTY_NOTICES.md`. GPL, AGPL and EPL projects are for ideas only: their code could not be part of a commercial licence. No licence means no copying.

## Borrow, in this order

### 1. Full ETF holdings instead of the top ten

- **Today:** the ETF analyst sees only the top holdings Yahoo lists, and abstains when they cover too little of the fund.
- **Better source:** [ucits-etf-issuer-holdings](https://github.com/DylanMerigaud/ucits-etf-issuer-holdings) (MIT, version 0.1.3) returns every holding by ISIN from iShares, Vanguard, Xtrackers, Amundi, SPDR and Invesco. Its only dependency is `httpx`, which InvestApp already uses. [etf-lookthrough](https://github.com/LucasRibeiroCaetano/etf-lookthrough) (MIT) shows how to match the same company across issuers and measure overlap between funds.
- **What it gives:** the real weight of a company, country or sector across all ETFs and stocks held, and a warning when two ETFs hold mostly the same shares.
- **Fit:** 72 of the 85 UCITS ETFs in `etfs_ucits.csv` are from those issuers, but only 34 of the 72 have an ISIN in the file. The others need one first.
- **Watch out:**
  - The project says iShares refuses most cloud servers and works from home connections. iShares is 47 of the 85 ETFs, so this matters for the choice of host.
  - [ImieiETF](https://github.com/FCLBAT/ImieiETF) (MIT), which does the same job, does not download from Xtrackers because its `robots.txt` excludes it. Check each issuer's terms, and leave Xtrackers as a manual file import.

### 2. A scorecard that says when a result could be luck

- **Today:** hit rate and average excess return per source.
- **Better source:** [ai-stock-analysis](https://github.com/KelvinYou/ai-stock-analysis) (MIT), file `backtest/stats.py`. Two short functions, standard library only: a Wilson interval around the hit rate, and an effective count that discounts views whose periods overlap.
- **What it gives:** "60% right, plausibly between 39% and 78%" instead of a bare 60% (12 of 20 views).
- **Later:** ai-hedge-fund now raises or cuts each analyst's weight by its track record, after at least 20 graded dates, between a quarter and double (`AllocationPolicy`, MIT). InvestApp can do the same in the blend once it has results.

### 3. Earnings quality and "what is already in the price"

- **Today:** the quality signal uses return on equity, margin and debt. Nothing checks whether profits turn into cash, or how much growth the price assumes.
- **Better source:** [earnings-desk](https://github.com/MozartofCode/Earnings-Intelligence-Agent) (MIT). `scores.py` has the Piotroski, Beneish, Altman and accrual checks; `dcf.py` solves for the growth that today's price requires. Both use the standard library only. They read SEC filings, so they cover US companies.
- **How to adapt:** keep the formulas and feed them from Yahoo, which means asking for more yearly figures: operating cash flow, total assets, receivables, debt and share count. Whether Yahoo has them for European companies is not tested. Skip banks and insurers, as the original does.
- **Use:** as facts for the three analysts and the deep dive. Pure arithmetic, so no AI cost.
- **Built (24 December 2026):** Yahoo does have these figures for European companies. Written from the general ideas, with no code from
  the project. The Piotroski, Beneish and Altman scores were left out: one number hides its reasons, so each point is shown by itself.

### 4. Hold each investment to its own thesis

- **Today:** the deep dive lists what would change its mind, and nothing looks at that list again.
- **Better source:** the `thesis-tracker` skill in earnings-desk (MIT): a written thesis, a few measurable pillars, "I am wrong if…" conditions fixed in advance, and a log that is never rewritten.
- **What it gives:** after new company figures arrive, the app checks the conditions and alerts when one is met.

### 5. Put new money where the portfolio is short

- **Today:** suggested amounts are worked out per asset or per assessment.
- **Idea:** split this month's contribution by how far each part is below target, so nothing has to be sold. The [method](https://dev.to/diegocard117/rebalancing-a-portfolio-without-selling-anything-the-contribution-algorithm-4gf9) is simple. The article gives no licence for its code, so write our own. [Wealthfolio](https://github.com/wealthfolio/wealthfolio) (AGPL) has a rebalancing planner worth looking at, not copying.

### 6. Real performance over time

- **Today:** holdings have one entry price and date. There is no record of buys, sells or dividends, so the app cannot show a true return over time.
- **Idea:** a transactions table, then time-weighted and money-weighted returns, as in Wealthfolio, [Ghostfolio](https://github.com/ghostfolio/ghostfolio) (both AGPL) and [Portfolio Performance](https://github.com/portfolio-performance/portfolio) (EPL). Ideas only. This is the largest item here, and tier 3 needs it too.

## For tier 3 (trading)

| Source | What to take |
|---|---|
| [Interactive Brokers' own AI connection](https://www.interactivebrokers.com/en/general/about/mediaRelations/7-28-26.php) (MCP, July 2026) | **Changes the plan.** The AI reads one authorised account and drafts orders; the client approves each one on IBKR's side. That matches the "approve each order" stage. [One user's report](https://marcelgautsche.de/en/insights/ibkr-mcp-claude-chatgpt.html) says paper accounts work. Compare it with `ib_async` before building. A mode [without approval](https://www.interactivebrokers.com/en/general/about/mediaRelations/10-21-26.php) exists since October; leave it off |
| [guardrail-trader](https://github.com/saifulislamamiyo/guardrail-trader) (MIT) | The best base for the policy engine: one file of plain rules (`risk/gate.py`). It tests orders one after another on a simulated portfolio, so several small orders cannot break a limit together. Python, Claude, paper account first |
| [serenity-guardrails](https://github.com/SerenityTn/serenity-guardrails) (Apache-2.0) | The three states *halted → reduce only → active*. A missing or damaged state file counts as halted, and moving up needs the owner's written approval |
| [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) (MIT) | Still the reference for the paper ledger with chained hashes |

## The original sources

| Source | Now | Verdict |
|---|---|---|
| ai-hedge-fund (MIT) | Version 2.7.2: five investor personas, backtests, paper funds, and weights that follow the track record. Its data still comes from a paid service | **Still the best single source.** Borrow parts, as before |
| TradingAgents (Apache-2.0) | A TypeScript program since November. The search turned up Python copies, none clearly a maintained successor | **Replaced** by our own deep dive. ai-stock-analysis is the closest Python and Claude example |
| ai-stock-analysis (MIT) | Its authors say their AI pipeline has not beaten buy-and-hold after costs | **Borrow the statistics,** and keep that warning in mind |

One [study of agent teams](https://arxiv.org/pdf/2512.08296) found that several agents did much better than one on finance *research* tasks. It did not measure investment returns. That supports the deep dive as a research aid, not as a predictor.

## Research skills for Claude, outside the app

- **[earnings-desk](https://github.com/MozartofCode/Earnings-Intelligence-Agent)** (MIT): 21 skills for one-off research on US companies, with figures cited to filings. Worth trying first. Its published test (five questions, scored by an AI) is encouraging but small.
- **[equity-research-skill](https://github.com/shiladityabiswas92/equity-research-skill)** (MIT): also covers UK, Indian and other listings, through web search.
- **[Anthropic's financial-services plugins](https://github.com/anthropics/financial-services)** (Apache-2.0): aimed at professionals; many of its data connections may need a subscription.

## Looked at and left out

- **openInvest: correction.** The earlier review listed it as MIT and suggested borrowing ideas. Its licence is a modified one that excludes Anthropic and Claude and reserves all rights against them. InvestApp is built with Claude, so take nothing from it.
- **[skfolio](https://pypi.org/project/skfolio/) and [Riskfolio-Lib](https://pypi.org/project/Riskfolio-Lib)** (BSD): good portfolio optimisers, but heavy to install. InvestApp's fixed caps are easier to explain.
- **[FinanceToolkit](https://pypi.org/project/financetoolkit/)** (MIT) and **[QuantStats](https://pypi.org/project/quantstats/)** (Apache-2.0): useful formulas, but they bring pandas and `yfinance`. Take single formulas if needed.
- **[Dexter](https://github.com/virattt/dexter)** (its README says MIT): a research agent in TypeScript that needs paid data.
- **Catalogues for the next review:** [awesome-finance-agents](https://github.com/bianhai-111/awesome-finance-agents).
