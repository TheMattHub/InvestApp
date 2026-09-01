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

## Suggested data flow

1. The user completes the onboarding questionnaire.
2. The profile service computes a core and satellite allocation.
3. Discovery providers return normalized candidate instruments.
4. The recommendation service scores and ranks those instruments.
5. The monitoring service re-checks tracked candidates on a schedule.
6. The notification service sends alerts when thresholds or relevant events are triggered.

## Persistence model for the next phase

When we add a database, the first tables should be:

- `users`
- `investor_profiles`
- `watchlists`
- `assets`
- `asset_snapshots`
- `recommendation_runs`
- `recommendations`
- `alert_events`
- `notification_deliveries`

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

Phase 1 can run as a small private app on one machine or VPS with SQLite, scheduled jobs, and SMTP or Telegram notifications.

Phase 2 can move to Postgres, background workers, and managed secret storage once more users or more provider traffic arrive.

## MVP runtime shape

For the first real continuous version, keep the runtime deliberately small:

- one FastAPI web process
- one separate worker process
- one SQLite database
- one saved default profile
- one recurring monitoring cycle

That gives the project persistence, restart safety, and observability without forcing a bigger infrastructure decision too early.
