# AI analysis tier (tier 2) — design

Date: 2026-10-29 · Status: draft for approval · Reviewed by a builder check (sizing gaps resolved)

## 1. Intent

InvestApp grows in three capability tiers, each built on the one below:

1. **Search and monitor** — what exists today (catalog, ranking, watchlist, portfolio, alerts).
2. **AI decision support** — this document.
3. **Execution and guardrails** — outlined in §11 only; designed later.

A typical user invests across regions (US, Europe, emerging markets), often through ETFs because
they are easy to pick, and would move toward individual **stocks and funds** given deep,
trustworthy context. Tier 2 exists to give that context: for a segment (sector, region,
index, asset type) or a single asset, tell them what looks worth buying, what to trim or sell,
roughly how much, and for how long to hold — with reasons they can read and check.

The current recommender (`services/recommendations.py`) is fast and covers every asset, but it
is shallow: profile fit plus a small news-sentiment nudge. Tier 2 adds depth **next to** it, not
in place of it.

## 2. Goals, non-goals, anti-goals

**Goals**
- Segment report: pick a segment in the Markets Explorer → get a ranked comparison of its best
  candidates plus the user's holdings in it, with rating, horizon, suggested amount and key risk.
- Single-asset deep dive on demand, with a readable full report.
- Free, math-only signals that strengthen the fast ranking for all ~1,300 active assets.
- Portfolio assessment: a whole-portfolio review against profile and market, which also proposes
  the caps that bound "how much" suggestions (§13a).
- Every AI view is logged and later graded against what actually happened (groundwork for tier 3).
- Stay inside a hard monthly AI budget, and be frugal well below it.

**Non-goals (tier 2)**
- No orders, no broker connection, no automatic changes to the portfolio or watchlist.
- No intraday or high-frequency analysis. Horizons are weeks to years.
- No replacement of the existing profile-fit score.

**Anti-goals** (a failure even if it "works")
- Spending money silently, or above the cap.
- Sending the user's personal financial data to a cloud AI provider (see §8).
- Presenting AI output as fact: every result must show its date, missing data, cost and an
  "AI opinion, not advice" note.
- Making the core app depend on AI packages or API keys. The app must install and run exactly as
  today with no AI configured.

## 3. Constraints

- **Budget:** one shared monthly AI cap, default **$90**, user-editable, and expected to shrink.
  Expected tier-2 spend is **$15–40/month**. Part of the cap will later go to tier 3 (§9).
- **Public repo:** this code ships in the public repo. No secrets, no personal data, no scrapers
  that break a site's terms (Morningstar scraping is ruled out; links stay links).
- **Dependencies:** core stays as is. AI code lives behind optional extras (§10).
- **Conventions:** follow the existing patterns — provider classes like `services/providers.py`,
  settings through `AppSettingsService._KEY_MAP`, tables in `storage.py`, jobs registered in
  `app.py` with APScheduler, UI in `templates/index.html`. Windows is the main dev platform.
- **Data quality differs by market:** some markets report half-yearly (South Africa, partly Hong
  Kong); some fields are missing (e.g. no ROE for RELIANCE.NS). Analysis must cope and say so.
- **Tests:** per `CLAUDE.md` cadence; no test may call a paid AI API. Live-API tests use the
  existing `integration` marker.

## 4. The analysis funnel

Three depths, each cheaper and broader than the next:

| Depth | What | Scope | Cost | When |
|---|---|---|---|---|
| 1. Fast ranking | today's profile-fit score + new quant signals (§5.2) | all active assets | free | nightly |
| 2. Segment analysis | persona analysts (stocks), look-through analyst (ETFs) | holdings, watchlist, pinned segments, or a segment on request | cents | weekly batch + on request |
| 3. Deep dive | TradingAgents multi-agent debate | one asset | ~$0.60 (Sonnet), ~$1.20 (Opus) | on demand only, after a cost confirmation |

A **segment** is whatever the Markets Explorer filters already express (type, sector, region,
index). The shortlist for depth 2 is the top N of the existing ranking within that segment
(N configurable, default 20) plus every held asset in the segment.

## 5. Data

### 5.1 Fundamentals provider (new)

A `FundamentalsProvider` in the style of the quote providers, with a cached result per symbol:

- **Yahoo** (primary, all regions). Verified on 2026-10-29 for US, EU (ENI.MI, ASML.AS) and EM
  (RELIANCE.NS, 0700.HK, PETR4.SA, 2330.TW, 005930.KS, NPN.JO, WALMEX.MX, BBCA.JK):
  - `v10/finance/quoteSummary` modules `financialData`, `defaultKeyStatistics`, `summaryProfile`
    → ~60 key stats (P/E, margins, ROE, debt, FCF, analyst targets, sector).
  - `ws/fundamentals-timeseries` → 4 annual and up to 5 quarterly statement points.
  - ETFs (SWDA.L, VWCE.DE, EIMI.L): `topHoldings`, `fundProfile`, `fundPerformance` → top 10
    holdings, sector/asset mix, fees, size, trailing returns.
  - Reuse the existing crumb/cookie handling in `YahooBatchedQuoteProvider`; don't duplicate it.
- **SEC EDGAR** companyfacts (official, US filers) as a second source where Yahoo is thin.
- **Funds:** out of the first increment. Later: parse the UCITS KID PDF (risk class 1–7, costs,
  performance scenarios). Yahoo returned nothing for the one fund probed.
- **Optional paid key** (EODHD or FMP): not built now; the provider interface must allow adding
  one the way Alpha Vantage / Twelve Data keys are optional today.

Storage: one row per symbol with the raw normalized payload, `fetched_at`, `latest_period`, and a
`content_hash`. Refresh weekly; financials only change quarterly or half-yearly.

Each snapshot carries a **data-gaps list** (fields expected but missing, periods missing,
half-yearly reporter flag) that every downstream analysis must display.

Known limitation to document in the UI: Yahoo dates statements by period end, not publication
date. Fine for live analysis; any future backtest would be slightly optimistic.

### 5.2 Quant signals (free, depth 1)

Pure-math signals over data the app already has (price history in `asset_price_snapshots`) plus
the fundamentals snapshot: momentum (e.g. 6–12 month), value ratios relative to sector peers in
the catalog, quality (ROE, margins, leverage), and earnings surprise drift where data allows.

Each returns a conviction in [-1, +1] (or "abstain") and a one-line reason. They feed the fast
ranking as an **extra, visible component** next to the profile-fit score, with a modest weight so
they cannot dominate profile fit. The exact signals, formulas and weights are the builder's call;
start with two or three simple, explainable ones.

## 6. Analysts (depth 2)

### 6.1 Shared interface (adapted from ai-hedge-fund)

Vendored design from ai-hedge-fund `hedge_fund/signals/base.py` (MIT; keep attribution in the
module docstring and a `THIRD_PARTY_NOTICES` entry). Each analyst:

- `predict(symbol, as_of, snapshot) -> AnalystView`
- `AnalystView`: `analyst`, `symbol`, `as_of`, `conviction` [-1, +1], `abstained`, `thesis`
  (2–4 sentences), `horizon_days` (declared per analyst), `data_gaps`, `model`, `cost_usd`.

### 6.2 Persona analysts (stocks)

Start with three personas whose views differ (e.g. a quality/moat investor, a deep-value investor,
a growth-at-reasonable-price investor). Each is a system prompt over a compact rendering of the
fundamentals snapshot — one AI call per stock per persona, JSON out (signal, confidence,
reasoning), mapped to conviction. Prompts may be adapted from ai-hedge-fund's.

**Cache:** key = (persona, prompt version, model, snapshot content hash). A persona only
re-reasons when the company publishes new figures, so most weekly re-runs are free.

### 6.3 Look-through analyst (ETFs)

Judges an ETF by its top holdings (reusing cached stock snapshots and persona views where they
exist), plus cost (TER), size, concentration and region/sector fit with the profile. It can run
math-only, with an optional single AI call to write the thesis. Design details are the builder's.

### 6.4 Aggregation

Per asset, blend the analyst convictions (weighted average, abstentions excluded) into a
**5-step rating**: Buy / Overweight / Hold / Underweight / Sell, the same scale TradingAgents uses,
so depth 2 and depth 3 results sit side by side.

## 7. Deep dive (depth 3) — TradingAgents

> **Update, 2026-12-22:** TradingAgents 1.0 is no longer a Python package, so this section and the
> TradingAgents row in §10 cannot be built as written. The working replacement and the
> alternatives are in the
> [Phase C plan](../plans/2026-12-22-ai-tier-phase-c-scorecard-deep-dive.md); the owner can still change it.

- Optional dependency, **pinned** to a tested version (v0.7.x at time of writing), installed via
  an extra (§10). Wrapped behind one InvestApp function; nothing else imports it.
- Runs as a background job (one at a time), never inside a request. Progress and result are
  stored; the UI polls like the catalog build does today.
- Stored per run: structured decision (rating, price target, time horizon, trader's entry and
  stop-loss, sizing hint as text), the full HTML report, model(s), tokens, cost, data gaps.
- Uses the asset's **regional benchmark** for grading (TradingAgents already supports this).
- Model mix is a setting: default Sonnet 5.5 for all steps; "thorough mode" per run uses Opus 5.5
  for the final decision steps.
- **Trigger:** "🔬 Deep dive" on an asset card → cost estimate and remaining budget → confirm.
  When the weekly scan turns negative on a held asset, the app **suggests** a deep dive; it never
  starts one by itself.
- TradingAgents is built for single stocks. For ETFs, offer the deep dive but warn that
  fundamentals-based parts will have little to work with.

## 8. AI providers and the privacy rule

One thin AI client module, two provider kinds:

- **Anthropic** via the official `anthropic` SDK (user's API key).
- **Local** via any OpenAI-compatible endpoint (Ollama, LM Studio, vLLM), cost recorded as $0.

**Privacy rule:** data is either *public* (prices, filings, news, the asset itself) or *personal*
(quantities, amounts, cash, cost basis, account or broker details, the portfolio as a whole).

- Personal data may only go to a **local** provider.
- Cloud providers receive public data plus, at most, "the user currently holds this asset".
- **Exception, opt-in (owner's decision):** a setting `ai_share_portfolio_weights` (default off in
  the public repo; the owner turns it on) lets cloud providers receive **portfolio weights as
  percentages only** — no amounts, quantities, cash, cost basis or account details. The owner has
  no machine for capable local models yet, so this is how the portfolio assessment (§13a) and
  held-asset deep dives run at first.
- Deep dives on held assets: with weights sharing off, a flat portfolio context; with it on, a
  **notional book** scaled to 100,000 in the base currency that reproduces the real weights, with
  `average_price` set to the current price so no gain/loss is revealed (my call). With a local
  model, the real context.
- The rule is enforced in code at the AI-client boundary (one function that builds every payload),
  not by convention, and is covered by tests — including a test that no amount, quantity or cash
  figure reaches a cloud payload.

Tier 3 agents that see the real portfolio use a local model when one is configured; until then,
the same weights-only rule applies (§11).

## 9. Budget

- Settings: `ai_monthly_budget_usd` (default 90), and per-tier shares (tier 2 gets 100% until
  tier 3 is active; then a configurable split).
- Every AI call records model, input/output/cache tokens and cost in an `ai_usage` table, tagged
  by tier and job type. Prices per model live in one table in code, easy to update.
- Before any paid job: estimate the cost. On demand jobs show "~$0.60 · $34 left this month" and
  need a confirm.
- **Hard stop:** no paid job starts if its estimate exceeds what is left in its tier's share.
  Scheduled batch jobs that hit the limit stop and report how far they got.
- Frugal defaults: weekly batch (not daily) for personas; overnight batch API (half price) for
  scheduled persona runs; Sonnet by default, Opus opt-in; cache hits before calls.
- System page shows month-to-date spend by tier and job type.

## 10. Reuse and dependency decisions

| Source | Decision | Why |
|---|---|---|
| ai-hedge-fund (MIT) | **Vendor and adapt** ~700 lines of ideas: analyst interface, persona prompts, blend → weights → hard clamps, scorecard measures | Small, fast-changing upstream; its data client (Financial Datasets, paid, US-centric) would be replaced anyway; avoids 5 LangChain packages and its terminal-UI stack |
| TradingAgents (Apache-2.0) | **Optional pinned dependency** behind one wrapper | Value is the whole multi-agent pipeline and data tools; too large to maintain ourselves |

Extras in `pyproject.toml`: `ai` (the `anthropic` SDK; local providers use the existing `httpx`)
and `deep` (`ai` + TradingAgents). Without them, AI features are hidden, not broken.

## 11. Tier 3 outline (not built now; tier 2 must not block it)

- `Broker` interface with a paper broker first (the existing virtual portfolios are a natural
  paper book), then Interactive Brokers via `ib_async`.
- A policy engine between any agent and the broker: max order size, max position %, daily loss and
  turnover caps, allowed universe and suitability, kill switch, live trading off by default, every
  decision logged. "Conviction requests, risk disposes" — clamps never redistribute exposure.
- Staged autonomy: suggest → approve each order → auto on paper → auto with a small real budget.
  An agent is promoted only on its scorecard (§12).
- Agents with portfolio access run on local models by default; tier 3 gets its own budget share.
- A cash balance managed directly in the app (synced from the broker once one is connected);
  tier-2 sizing switches from the profile budget to this balance.

## 12. Decision log and scorecard (built in tier 2)

- Every AI view (depth 2 per analyst and blended; depth 3 decisions) is appended to a
  `ai_decisions` table: symbol, source, rating/conviction, horizon, price at decision, regional
  benchmark, model, prompt version. Never edited after insert.
- A nightly job settles views whose horizon has passed: excess return vs the regional benchmark.
- Per analyst / source: hit rate, average excess return, count pending. Shown in the UI so the
  user can see which sources deserve trust before tier 3 uses them.

## 13. Sizing ("how much")

Sizing is deterministic and comes from InvestApp, never from free AI text.

**Money base (owner's decision):** current holdings value (in EUR, see below) plus the profile's
`lump_sum_amount` / `monthly_budget` as the money to deploy. No new cash field in tier 2; tier 3
adds a cash balance managed in the app (§11), and sizing then switches to it.

- Inputs: blended rating/conviction, the profile's risk level, current portfolio weights.
- Output: a suggested amount in € drawn from the lump sum or monthly budget, shown with the
  resulting % of the portfolio and the horizon from the analyst views. TradingAgents' own sizing
  hint is shown as text, for reference only.
- **Replaces** today's lump-sum / PAC / wait advice (`recommendations._compute_investment_strategy`)
  on cards that have an AI view, so a card never shows two "how much" answers that disagree.
  Cards without an AI view keep today's advice. (My call.)
- **Default caps (owner chose "balanced")**, fixed in code during tier 2, editable later:

  | Limit | Default |
  |---|---|
  | Single stock | 5% of portfolio |
  | Sector/theme ETF or active fund | 15% |
  | Broad world/region ETF | no position cap |
  | Any one sector (look-through) | 30% |
  | Any one region (look-through) | 75% |
  | Exposure outside the base currency | shown, not capped |

  A suggestion never pushes any limit over its cap; exposure removed by a clamp is not moved to
  other assets.
- **Look-through exposure (my call):** an ETF's sector, region and currency exposure is counted
  from what it holds (catalog `regions`/`sectors`, refined by Yahoo `topHoldings` sector weights
  where available), not from its trading currency. VWCE.DE counts mostly as US/USD.

**Base-currency conversion (prerequisite, owner's decision):** today `portfolio.py` sums USD,
HKD, EUR and other prices as raw numbers (only GBp→GBP is handled), so portfolio weights are
wrong for a multi-currency portfolio. Increment 0 adds FX rates (Yahoo `EURUSD=X`-style quotes
through the existing provider stack, cached daily) and converts all portfolio values to the
profile's existing `UserProfile.base_currency` (EUR for the owner; never hard-code EUR). This
fixes the Portfolio page and `build_allocation_context` too, and touches core code and existing
tests. Everywhere this document says "EUR" or "€", read "the profile's base currency".

## 13a. Portfolio assessment (new feature; owner's idea)

A review of the **whole portfolio** against the profile and the current market. On demand, plus a
monthly scheduled run. One AI call (Sonnet by default; ~$0.05–0.15 per run), weights only (§8).

**Inputs:** portfolio weights by asset, region, sector and currency (look-through, base currency);
the profile (risk level, horizon, goals — no amounts); market context the app already has or will have — `services/macro.py` (FRED), regional index
momentum from price history, and valuation aggregates from fundamentals snapshots. Exact market
inputs are the builder's call.

Note: the monthly budget and lump sum are amounts, so they stay out of cloud payloads; the
assessment proposes percentages, and code converts them to amounts locally.

**Outputs:**
- **Diagnosis:** diversification, concentration, region/sector/currency balance, fit with the risk
  profile, and exposure to the current market climate. Readable text plus a few scored dimensions.
- **Proposed caps** adapted to the user and the market (e.g. "US region 65% while valuations are
  stretched"; "single stock 7% given the long horizon"), each with a reason.
- **Rebalancing ideas:** over/under-weight areas as target percentages; code turns them into
  amounts from the monthly budget, inside the current caps.

**How caps change (my recommendation, to confirm):**
- **Outer bounds** set only by the user, never crossable by any AI (defaults: single stock 10%,
  sector/theme ETF or fund 25%, sector 40%, region 85% — i.e. the "looser" set).
- **Current caps** start at the "balanced" defaults (§13) and live inside the outer bounds.
- AI proposals that **tighten** a cap apply immediately; proposals that **loosen** one wait for
  the user's approval. This keeps a tier-3 agent from relaxing its own guardrails.
- Every cap change (proposed, applied, approved, rejected) is logged with its reason in an
  append-only table. How to grade cap calls is left for later; logging starts now.
- Sizing (§13) only ever reads the current caps; the AI never sizes directly.

## 14. UI (layout left to the builder)

- Markets Explorer: an "AI view" badge on cards that have one (rating + age), a "🔬 Deep dive"
  button, and a "Analyse this segment" action using the current filters.
- Segment report: comparison table (asset, rating, conviction per analyst, horizon, suggested
  amount, key risk, data gaps), "consider buying" and "consider trimming" lists, links to reports.
- Deep-dive report view: structured decision on top, full TradingAgents report below.
- Settings: AI section (provider, API key, local endpoint, models per step, budget and shares,
  pinned segments).
- System page: spend meter and scorecard summary.

## 15. Suggested increments

Each ships on its own and is useful alone:

0. Conversion of portfolio values to the profile's base currency (§13) — a fix the app needs anyway.
1. Fundamentals provider + data gaps + quant signals in the fast ranking (no AI, no cost).
2. AI client, privacy rule, budget ledger and settings (one test call path, local and Anthropic).
3. Persona analysts + ETF look-through + weekly batch + decision log.
4. Segment report UI + sizing rules with fixed caps.
4a. Portfolio assessment + AI-proposed caps (§13a).
5. TradingAgents deep dive (optional extra).
6. Scorecard settlement and display.

## 16. Left to the builder

Exact quant formulas and weights; persona choice and prompt wording; table schemas beyond the
fields named here; UI layout and styling (follow existing `index.html` patterns); the regional
benchmark mapping (one ETF or index per region, e.g. US / Europe / EM / global); job times
(avoid the existing 02:00–06:00 jobs); retry and rate-limit handling for Yahoo.
