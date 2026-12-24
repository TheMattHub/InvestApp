# Architecture

## Product boundary

InvestApp should act as an explainable investment research assistant. It is not a broker, not an execution engine, and not a replacement for due diligence.

## Design goals

- Start simple enough for one private user.
- Keep the recommendation engine explainable.
- Prefer structured APIs over brittle scraping.
- Support easy expansion to a second user later.
- Keep the ingestion and scoring pipeline modular.

## High-level components

### 1. Profile service

Collects and stores user preferences, budget, objectives, constraints, preferred asset classes, region exposure, and sector interests. Converts those answers into a stable investment profile and a target allocation suggestion.

### 2. Discovery service

Finds candidate instruments from APIs or curated provider feeds. This layer should normalize metadata such as asset class, region, sector, currency, costs, income profile, and risk labels.

### 3. Recommendation service

Scores candidates against the user profile. The score should be explainable and composed of visible factors such as:

- asset-type fit
- region fit
- sector/theme fit
- objective fit
- risk alignment
- role in portfolio

### 4. Monitoring service

Runs on a schedule and refreshes provider data. It should track:

- price and trend changes
- volume spikes
- drawdowns and recovery
- valuation or yield deltas
- dividend, earnings, or macro events
- recommendation-score changes

### 5. Notification service

Turns monitoring results into human-friendly alerts. Each alert should include:

- what changed
- why it matters
- which profile preference it relates to
- suggested next action such as review, add to watchlist, or ignore

### 6. Web dashboard

Provides:

- profile setup
- watchlist management
- recommendation review
- alert history
- provider health visibility

### 7. AI analysis tier (optional)

Installed with the `ai` extra; the app runs unchanged without it.

- `services/ai_client.py` calls Anthropic (official SDK, Batch API for the weekly run) or any OpenAI-compatible local model.
- `services/ai_budget.py` reserves the worst-case cost before every call against a monthly cap and settles real usage after.
- `services/ai_payload.py` builds prompts from allow-listed fields only; `services/ai_privacy.py` blocks any cloud prompt that contains the user's amounts.
- `services/analysis/` holds the stock analysts, the ETF look-through, the 5-step blend and the segment runner; every view goes to an append-only decision log.
- `services/analysis/scorecard.py` settles each logged view once at its horizon against its regional benchmark and reports hit rate (with a 95% range that discounts repeated views on one asset) and excess return per source.
- `services/analysis/deep_dive.py` runs a debate about one asset on request: a case for it, a case against it, then a decision. The cost of all three calls is reserved first, and finished debates go to the decision log.
- `services/sizing.py` and `services/caps.py` turn ratings into amounts locally, within caps the AI may tighten but never loosen without approval.
- `services/portfolio_assessment.py` runs the monthly whole-portfolio review.

## Data flow

1. The user completes the onboarding questionnaire.
2. The profile service computes a core and satellite allocation.
3. Discovery providers return normalized candidate instruments from the active universe.
4. The recommendation service scores and ranks them (profile fit plus free quant signals).
5. The monitoring service re-checks tracked candidates on a schedule, by cost tier.
6. The notification service sends alerts when thresholds or relevant events are triggered.
7. Optionally, the AI tier adds analyst views, segment reports and a portfolio assessment.

## Persistence

One SQLite database (WAL mode), created on first run. Main groups of tables:

- profile, watchlist and holdings (with purchase-date exchange rates)
- asset catalog with full-text search, index memberships and cost tiers
- price snapshots and history, FX rates, fundamentals snapshots, company statements, company lists of held ETFs
- recommendation runs, alert events and notification deliveries
- AI usage, decision log, batches, cap changes and portfolio assessments (append-only where they record decisions)

## Provider strategy

Use a provider interface so the app can start with demo data and later switch to live services without changing the scoring logic.

Recommended provider categories:

- market data provider for prices, candles, and quotes
- fund metadata provider for ETF facts and bond details
- news or event provider for headlines and corporate events
- screening provider for discovery queries

Preferred order of operations:

1. Official or structured APIs
2. Aggregator APIs with stable schemas
3. Targeted HTML parsing only when necessary and legally acceptable

## Recommendation approach

Keep the first scoring model rules-based. That gives you:

- easy debugging
- clear explanations
- stable behavior with small data volumes
- lower risk than early ML

Later, a learning layer can tune weights based on feedback, but it should never hide the main reasons behind a recommendation.

## Security and compliance notes

- Store secrets in environment variables.
- Keep per-user notification settings isolated.
- Log recommendation reasons for auditability.
- Add a clear disclaimer in the UI that the app provides research support, not financial advice.

## Deployment path

Today InvestApp runs as one process on one machine or VPS: FastAPI, APScheduler jobs inside the same process, one SQLite database, SMTP or Telegram notifications. A login (`INVESTAPP_AUTH_USERNAME` / `_PASSWORD`) is needed whenever it is reachable from other devices, and the app refuses to start without one when `INVESTAPP_ENV=production`. A Docker image and compose file are included, and the page installs to a phone's home screen.

Next: choose the always-on host ([U3 plan](superpowers/plans/2026-12-22-u3-phone-only-use.md)) so the app can be used from a phone without a computer running. Postgres and separate workers only if more users or more provider traffic arrive.