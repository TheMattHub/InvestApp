# Roadmap

InvestApp grows in three capability tiers. Each tier builds on the one below and can be
used on its own.

| Tier | What it adds | Status |
|---|---|---|
| 1. Search and monitor | Catalog, ranking, watchlist, portfolio, alerts | Shipped (v1.0) |
| 2. AI decision support | Fundamentals, quant signals, AI analysts, deep dives, portfolio assessment | Phases A, B and B2 built |
| 3. Execution and guardrails | Broker connection, policy engine, staged autonomy | Outlined |

Design for tiers 2 and 3: [AI analysis tier design](superpowers/specs/2026-10-29-ai-analysis-tier-design.md).

## Tier 1 — Search and monitor (shipped)

- **Phase 0, foundation:** product brief, codebase, models and service boundaries, SQLite runtime and worker loop.
- **Phase 1, profile and fit engine:** onboarding questionnaire, saved profile, target allocation summaries, explainable fit factors.
- **Phase 2, discovery and market data:** provider interfaces, live market data, normalized candidates, watchlists.
- **Phase 3, recommendations:** profile-fit scoring, ranking by role and conviction, rationale and portfolio roles.
- **Phase 4, monitoring and alerts:** scheduled refresh jobs, score changes and market events, email and Telegram alerts.

## Tier 2 — AI decision support

Increments from the design (§15). Each ships on its own and is useful alone.

### Phase A — Foundations · [plan](superpowers/plans/2026-10-29-ai-tier-phase-a-foundations.md) · done (branch `feature/ai-tier`)

- **0. Base-currency conversion:** portfolio values converted to the profile's base currency; fixes multi-currency weights.
- **1. Fundamentals and quant signals:** Yahoo fundamentals for US, EU and emerging-market stocks and ETFs, with data gaps listed; free momentum, quality and value signals in the fast ranking.
- **2. AI client, privacy rule, budget:** Anthropic and local-model client; monthly cap ($90 default) with tier shares; cloud payloads never carry amounts.

### Phase B — Analysis and sizing · done (branch `feature/ai-tier`)

- **3. Persona analysts and ETF look-through:** three investor personas for stocks, a holdings-based analyst for ETFs, weekly run (cached; half-price Batch API since B2) on holdings, watchlist and pinned segments; append-only decision log.
- **4. Segment report and sizing:** "Analyse this segment" in the Markets Explorer; comparison table; suggested amounts from the profile budget within the balanced caps (stock 5%, sector/theme ETF or fund 15%, sector 30%, region 75%).
- **4a. Portfolio assessment:** whole-portfolio diagnosis against profile and market; AI-proposed caps (tightening applies, loosening needs approval; outer bounds set by the user only); rebalancing ideas.

### B2 — Deferred items and phone · [plan](superpowers/plans/2026-10-31-ai-tier-b2-deferred-and-phone.md) · done

- Batch API for the weekly analysis, AI-written ETF thesis, per-region and per-sector caps, cost basis at the purchase-date exchange rate.
- Phone layout with a bottom tab bar. Next (U3): use the app from the phone alone (always-on host, login, home-screen install).

### Phase C — Depth and accountability (plan written after Phase B ships)

- **5. Deep dive (built):** a debate about one asset inside InvestApp (a case for, a case against, a decision), on demand with a cost confirmation. It replaces the planned TradingAgents extra, whose current version is no longer a Python library. This approach is a working choice that the owner has not confirmed.
- **6. Scorecard:** AI views settled at their horizon against regional benchmarks; hit rate and excess return per source.

Later in tier 2: fund analysis from UCITS KID documents; SEC EDGAR fallback if Yahoo shows gaps; optional paid data key.

## Tier 3 — Execution and guardrails (outline)

Designed after tier 2 has a track record on its scorecard.

- Broker interface: paper broker first (on top of virtual portfolios), then Interactive Brokers via `ib_async`.
- Cash balance managed in the app, synced from the broker; sizing switches to it.
- Policy engine between agents and broker: order, position, daily-loss and turnover limits, allowed universe, kill switch, live trading off by default, every decision logged.
- Staged autonomy: suggest → approve each order → automatic on paper → automatic with a small real budget, with promotion based on the scorecard.
- Agents that see the real portfolio use a local model when available; otherwise the percentages-only rule. Tier 3 gets its own share of the AI budget.

## Other

- **Small multi-user support:** authentication, separate profiles and watchlists, per-user notification preferences, deployment for a shared family app.
