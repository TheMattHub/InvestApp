# AI Tier — Phase A (Foundations) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the three foundations every later AI feature stands on: portfolio values in the profile's base currency (increment 0), free global fundamentals plus math-only signals in the fast ranking (increment 1), and a budget-capped, privacy-enforcing AI client (increment 2).

**Architecture:** New focused service modules under `src/investapp/services/` (`fx.py`, `fundamentals.py`, `quant_signals.py`, `ai_budget.py`, `ai_privacy.py`, `ai_client.py`), new tables appended to `_SCHEMA_STATEMENTS` in `storage.py`, new models in `models.py`, settings keys in `app_settings._KEY_MAP`, one new router `routers/ai.py`. Yahoo cookie/crumb auth is extracted once from `YahooBatchedQuoteProvider` and shared. No AI package is needed unless the `ai` extra is installed.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite, httpx, APScheduler, pytest; optional `anthropic` SDK (extra `ai`).

**Spec:** `docs/superpowers/specs/2026-10-29-ai-analysis-tier-design.md` (§5, §8, §9, §13 "Base-currency conversion", §15 increments 0–2).

**Later phases:** increments 3–6 and 4a get their own plans once this phase has shipped, so they build on the real interfaces produced here (see `docs/roadmap.md`).

## Global Constraints

- Core install unchanged: the app must start and all existing tests pass with no AI extra, no API key, no network.
- No test may call Yahoo, Anthropic or any network service unless marked `@pytest.mark.integration`; add stubs to `tests/conftest.py::_fast_test_defaults` for every new network path.
- Never hard-code EUR: the target currency is `UserProfile.base_currency` (default `"EUR"` when no profile is saved).
- Never sum amounts in different currencies; a holding without an FX rate is excluded from totals and listed.
- Default monthly AI budget: `90` USD. Tier-3 share default `0` %.
- Model IDs exactly: `claude-haiku-5-5` ($0.10 / $0.50 per MTok in/out), `claude-sonnet-5-5` ($2.00 / $10.00), `claude-opus-5-5` ($4.00 / $20.00); cache read = 0.1× input price, cache write = 1.25× input price, Batch API = 0.5× all prices; local models cost 0.
- Default models: `ai_model_default = claude-sonnet-5-5`, `ai_model_thorough = claude-opus-5-5`.
- Privacy: cloud payloads never contain amounts, quantities, cash, cost basis, lump sum, monthly budget or account details. Portfolio weights (percentages) only when `ai_share_portfolio_weights = 1` (default `0`).
- Quant signals add at most ±8 points to `match_score` (region match is +14, primary sector +12).
- All new Pydantic models (`PeriodFigures`, `FundProfile`, `FundamentalsSnapshot`, `FundamentalsRefreshReport`, `QuantSignal`, `QuantSignalSet`, `AiUsage`, `AiRequest`, `AiResult`) live in `models.py`; exceptions live in the module that raises them.
- Deliberate deferrals from the spec: the SEC EDGAR fallback (§5.1) waits until Phase A data shows Yahoo gaps for US filers (the probe found none); the "period-end dating" UI note (§5.1) ships with the first AI result views in Phase B.
- Follow repo conventions: settings via `AppSettingsService`, tables in `_SCHEMA_STATEMENTS`, repository methods on `AppRepository`, `get_connection()` context manager, tests with a `tmp_path` DB fixture as in `tests/test_portfolio_service.py`.
- Test commands: focused `.venv/Scripts/python.exe -m pytest tests/<file> -q`; full fast set `.venv/Scripts/python.exe -m pytest tests/ -q` once per increment. (Create `.venv` first if missing: `py -3.12 -m venv .venv && .venv/Scripts/python.exe -m pip install -e .[dev]`.)
- Commit after each task on branch `feature/ai-tier`; do not push.

## Review Focus

1. **Holding with an empty or unknown currency** (manual/external entries often have `price_currency=""`): the value is treated as the price snapshot's currency, else the base currency, and is never silently mixed with another currency → test in Task 2.
2. **Offline / FX fetch fails**: the Portfolio page still loads using the last known rates of any age; with no rate at all, affected holdings are listed in `unconverted_symbols` and excluded from totals → tests in Task 1 and Task 2.
3. **Yahoo returns 200 with partial or empty data, or 404** (EM gaps, funds): the snapshot carries `data_gaps` or is `None`; one bad symbol never aborts a refresh batch → tests in Task 4 and Task 5.
4. **Two AI jobs racing for the last dollars of budget**: only one may proceed; the cap is never exceeded → test in Task 8.
5. **Budget lowered below what was already spent this month**: remaining is 0 (never negative) and every paid call is refused with a clear error → test in Task 8.

---

## Increment 0 — Base-currency conversion

### Task 1: FX rate cache and service

**Files:**
- Create: `src/investapp/services/fx.py`
- Modify: `src/investapp/storage.py` (append table to `_SCHEMA_STATEMENTS`; add repo methods)
- Modify: `tests/conftest.py` (stub FX fetch in `_fast_test_defaults`)
- Test: `tests/test_fx.py`

**Interfaces:**
- Produces:
  - table `fx_rates (pair TEXT PRIMARY KEY, rate REAL NOT NULL, fetched_at TEXT NOT NULL)`; `pair` is the Yahoo symbol, e.g. `"USDEUR=X"`.
  - `AppRepository.upsert_fx_rates(rates: dict[str, float]) -> None`
  - `AppRepository.get_fx_rates(pairs: list[str]) -> dict[str, tuple[float, str]]` (pair → (rate, fetched_at ISO))
  - `fx.normalize_currency(code: str | None) -> str | None` — uppercases ISO codes; `None`/`""` → `None`. (Pence `GBp`/`GBX` are handled earlier by `portfolio._normalize_money`.)
  - `class FxService(repo: AppRepository, provider: QuoteProvider | None = None, max_age_hours: int = 24)`
    - `rates_to(base: str, currencies: set[str]) -> dict[str, float]` — currency → multiplier into `base`; `base` itself → `1.0`; currencies with no rate at all are omitted.
    - `_fetch_rates(pairs: list[str]) -> dict[str, float]` — the only network call; default provider `YahooBatchedQuoteProvider()`; uses `QuoteSnapshot.latest_price`.

- [ ] **Step 1: Write the failing tests** in `tests/test_fx.py` with a `repo` fixture like `tests/test_portfolio_service.py` and a fake provider class whose `fetch_quotes(symbols)` returns `QuoteSnapshot`s from a dict and records calls:
  - `test_base_currency_rate_is_one`: `rates_to("EUR", {"EUR"}) == {"EUR": 1.0}` and the fake provider is never called.
  - `test_fresh_cached_rate_used_without_fetch`: pre-store `{"USDEUR=X": 0.9}`; result `{"USD": 0.9}`; no provider call.
  - `test_missing_rate_fetched_and_stored`: provider returns `USDEUR=X → 0.92`; result `{"USD": 0.92}`; `repo.get_fx_rates(["USDEUR=X"])["USDEUR=X"][0] == 0.92`.
  - `test_stale_rate_refreshed`: stored rate with `fetched_at` 25 h ago is replaced by the fetched one.
  - `test_fetch_failure_falls_back_to_stale_rate`: provider returns `{}`; stale stored `0.88` is returned.
  - `test_unknown_currency_omitted`: provider returns `{}`, nothing stored → `rates_to("EUR", {"XYZ"}) == {}`.
  - `test_base_currency_other_than_eur`: `rates_to("USD", {"EUR"})` asks for pair `"EURUSD=X"`.

- [ ] **Step 2: Run them to verify they fail**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_fx.py -q` — Expected: FAIL (`ModuleNotFoundError: investapp.services.fx`).

- [ ] **Step 3: Implement** the table, the two repo methods and `fx.py` per the Interfaces block. Pair naming: `f"{currency}{base}=X"`. Refresh all missing-or-stale pairs in one `fetch_quotes` call.

- [ ] **Step 4: Stub the network path for the test suite** — in `tests/conftest.py::_fast_test_defaults`, `monkeypatch.setattr(fx.FxService, "_fetch_rates", lambda self, pairs: {})`. Tests in `test_fx.py` inject their own provider, so they are unaffected.

- [ ] **Step 5: Run the tests to verify they pass**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_fx.py -q` — Expected: 7 passed.

- [ ] **Step 6: Commit** — `git commit -m "feat(fx): cached FX rates in the profile's base currency"`

### Task 2: Portfolio values in the base currency

**Files:**
- Modify: `src/investapp/services/portfolio.py` (`get_portfolio_summary`, `get_allocation_breakdown`, `build_allocation_context`)
- Modify: `src/investapp/models.py` (`EnrichedHolding`, `PortfolioSummary`, `AllocationBreakdown`)
- Test: `tests/test_portfolio_service.py`

**Interfaces:**
- Consumes: `FxService.rates_to(base, currencies)`, `fx.normalize_currency` (Task 1); `AppRepository.get_profile(profile_id)`.
- Produces:
  - `PortfolioService.__init__(self, fx_service_factory: Callable[[AppRepository], FxService] | None = None)` — default builds `FxService(repo)`; existing `PortfolioService()` calls keep working.
  - `portfolio._base_currency(profile_id: str, repo: AppRepository) -> str` — profile's `base_currency`, `"EUR"` when no profile.
  - `EnrichedHolding.fx_rate: float | None = None` — multiplier used; `current_price` stays in the asset's own currency; `current_value`, `cost_basis`, `unrealized_pnl` are in the base currency.
  - `PortfolioSummary.base_currency: str = "EUR"`, `PortfolioSummary.unconverted_symbols: list[str] = []`
  - `AllocationBreakdown.base_currency: str = "EUR"`, `AllocationBreakdown.unconverted_symbols: list[str] = []`
- Currency resolution per holding (Review Focus 1): value currency = price snapshot's currency (after `_normalize_money`); cost currency = entry's `price_currency`, else the snapshot's, else the base currency.

- [ ] **Step 1: Write the failing tests** (inject a stub FX service via `fx_service_factory`):
  - `test_summary_converts_usd_to_eur`: EUR holding 10 × 100 EUR and USD holding 10 × 100 USD (price snapshots stored with `repo.save_price_snapshot`), rate USD→EUR 0.5 → `total_current_value == 1500.0`, `base_currency == "EUR"`.
  - `test_pence_then_fx`: GBp snapshot 1000 for 1 unit, rate GBP→EUR 1.2 → `current_value == 12.0`.
  - `test_missing_rate_excluded_and_listed`: rate for HKD missing → HKD holding absent from totals, `unconverted_symbols == ["0700.HK"]`, page data still returned.
  - `test_base_currency_from_profile`: saved profile with `base_currency="USD"` and EUR holding, rate EUR→USD 1.1 → totals in USD, `base_currency == "USD"`.
  - `test_allocation_weights_use_converted_values`: EUR 1000 and USD 1000 at 0.5 → region weights `66.7` / `33.3`.
  - `test_empty_entry_currency_uses_snapshot_currency`: entry with `price_currency=""`, snapshot in USD, rate 0.5 → cost basis converted with 0.5.
  - Existing tests in the file must still pass unchanged (their holdings are all EUR).

- [ ] **Step 2: Run to verify they fail** — `pytest tests/test_portfolio_service.py -q` → new tests FAIL.

- [ ] **Step 3: Implement** the conversion in all three methods; compute the rate map once per call from the set of currencies present.

- [ ] **Step 4: Run to verify they pass** — `pytest tests/test_portfolio_service.py tests/test_routers_api.py -q` → all pass.

- [ ] **Step 5: Commit** — `git commit -m "fix(portfolio): convert holdings to the profile's base currency"`

### Task 3: Show the base currency on the Portfolio page

**Files:**
- Modify: `src/investapp/templates/index.html` (Portfolio KPI block near `_fmt(summary.total_current_value)`, ~line 4184; allocation section)
- Test: `tests/test_routers_api.py`

**Interfaces:**
- Consumes: `PortfolioSummary.base_currency`, `.unconverted_symbols`; `AllocationBreakdown.base_currency`, `.unconverted_symbols` (Task 2).

- [ ] **Step 1: Write the failing test** `test_portfolio_summary_reports_base_currency`: `GET /api/portfolio/summary` JSON has `base_currency == "EUR"` and `unconverted_symbols == []`.
- [ ] **Step 2: Run to verify it fails, then passes after Task 2 is merged** (it may already pass; if so, keep it as a contract test).
- [ ] **Step 3: Update the UI**: show the base-currency code beside every total (value, cost basis, P&L, allocation market values); when `unconverted_symbols` is non-empty, show one muted line: `No exchange rate for {symbols} — excluded from totals.` Escape symbols with the existing `_esc` helper.
- [ ] **Step 4: Check in the running app** (use the `run` skill): Portfolio page shows `EUR` next to totals; with a holding in an unknown currency, the warning line appears.
- [ ] **Step 5: Run the fast set** — `pytest tests/ -q` → all pass (157 + new).
- [ ] **Step 6: Commit** — `git commit -m "feat(ui): show base currency and unconverted holdings on Portfolio"`

---

## Increment 1 — Fundamentals and quant signals

### Task 4: Shared Yahoo auth and the fundamentals fetcher

**Files:**
- Modify: `src/investapp/services/providers.py` (extract crumb auth from `YahooBatchedQuoteProvider`)
- Create: `src/investapp/services/fundamentals.py`
- Modify: `src/investapp/models.py` (new models below)
- Create: `tests/fixtures/yahoo/` JSON fixtures (see Step 1)
- Test: `tests/test_fundamentals.py`, existing `tests/test_providers.py`

**Interfaces:**
- Produces:
  - `providers.YahooAuth` with `ensure(client: httpx.Client, force: bool = False) -> bool` and properties `crumb: str | None`, `user_agent: str` — the existing `_ensure_auth` logic moved verbatim; `YahooBatchedQuoteProvider` uses a `YahooAuth` instance; behaviour unchanged.
  - Models in `models.py`:
    - `PeriodFigures(period_end: str, revenue: float | None, net_income: float | None, free_cash_flow: float | None)`
    - `FundProfile(expense_ratio: float | None, total_assets: float | None, family: str | None, top_holdings: list[dict] , sector_weights: dict[str, float], asset_mix: dict[str, float])` — `top_holdings` items: `{"symbol", "name", "weight"}`
    - `FundamentalsSnapshot(symbol: str, fetched_at: str, kind: Literal["stock", "fund"], sector: str | None, industry: str | None, country: str | None, currency: str | None, metrics: dict[str, float | None], annual: list[PeriodFigures], quarterly: list[PeriodFigures], fund: FundProfile | None, data_gaps: list[str], half_yearly_reporter: bool, content_hash: str)`
  - Stock `metrics` keys (exact): `pe_trailing, pe_forward, price_to_book, roe, gross_margin, operating_margin, profit_margin, debt_to_equity, current_ratio, revenue_growth, earnings_growth, free_cash_flow, market_cap, target_mean_price, recommendation_mean`.
  - `fundamentals.parse_quote_summary(symbol: str, payload: dict) -> dict` and `fundamentals.parse_timeseries(payload: dict) -> tuple[list[PeriodFigures], list[PeriodFigures]]` — pure functions.
  - `fundamentals.build_snapshot(symbol: str, summary: dict, annual, quarterly, fetched_at: str) -> FundamentalsSnapshot` — fills `data_gaps` and `content_hash`.
  - `class YahooFundamentalsProvider(auth: YahooAuth | None = None)` with `fetch(symbol: str) -> FundamentalsSnapshot | None`.
- Endpoints (verified 2026-10-29): `https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}?modules=financialData,defaultKeyStatistics,summaryProfile,topHoldings,fundProfile&crumb=…` and `https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}?type=annualTotalRevenue,annualNetIncome,annualFreeCashFlow,quarterlyTotalRevenue,quarterlyNetIncome,quarterlyFreeCashFlow&period1=<5y ago epoch>&period2=<now epoch>&crumb=…`.
- Rules:
  - `kind = "fund"` when `topHoldings` has holdings or `fundProfile` is present; else `"stock"`.
  - `data_gaps`: `"missing:<metric>"` per stock metric that is `None`; `"no_quarterly_data"` when quarterly is empty; `"short_history"` when fewer than 3 annual points; for funds `"no_holdings"` when `top_holdings` is empty.
  - `half_yearly_reporter`: ≥2 quarterly points and median gap between consecutive `period_end`s > 120 days.
  - `content_hash`: sha256 of `json.dumps` (sorted keys) of `metrics`, `annual`, `quarterly`, `fund` — excludes `fetched_at`.
  - `fetch` returns `None` on 404 or when both calls yield nothing; a 401 refreshes auth once.

- [ ] **Step 1: Capture fixtures.** With network, save trimmed real responses for `ENI.MI` (stock), `NPN.JO` (no quarterly), `SWDA.L` (ETF) for both endpoints as `tests/fixtures/yahoo/<symbol>_summary.json` and `<symbol>_timeseries.json`. Remove fields not used by the parser to keep them small.
- [ ] **Step 2: Write the failing tests** in `tests/test_fundamentals.py` (fixtures only, no network):
  - `test_parse_stock_metrics`: ENI.MI → `kind == "stock"`, `metrics["roe"]` is a float, `sector` non-empty.
  - `test_parse_timeseries_periods`: ENI.MI → 4 annual points, ≥4 quarterly, ascending `period_end`.
  - `test_no_quarterly_data_gap`: NPN.JO → `"no_quarterly_data" in data_gaps`.
  - `test_etf_profile`: SWDA.L → `kind == "fund"`, `len(fund.top_holdings) == 10`, `sector_weights` non-empty.
  - `test_missing_metric_listed_as_gap`: summary with `returnOnEquity` removed → `"missing:roe" in data_gaps`.
  - `test_content_hash_ignores_fetched_at`: same data, different `fetched_at` → equal hashes.
  - `test_fetch_404_returns_none`: `httpx.MockTransport` returning 404 → `None`.
- [ ] **Step 3: Run to verify they fail** — `pytest tests/test_fundamentals.py -q` → FAIL.
- [ ] **Step 4: Implement** `YahooAuth` extraction, the models and `fundamentals.py` per the Interfaces block. Inject the HTTP client/transport through the constructor so tests can pass `httpx.MockTransport`.
- [ ] **Step 5: Run** — `pytest tests/test_fundamentals.py tests/test_providers.py -q` → all pass.
- [ ] **Step 6: Add one integration test** `test_yahoo_fundamentals_live` in `tests/test_integration_network.py` (`@pytest.mark.integration`): `fetch("ASML.AS")` returns a stock snapshot with ≥10 non-null metrics.
- [ ] **Step 7: Commit** — `git commit -m "feat(fundamentals): Yahoo fundamentals snapshots with data gaps"`

### Task 5: Fundamentals storage, refresh service and weekly job

**Files:**
- Modify: `src/investapp/storage.py` (table + repo methods)
- Modify: `src/investapp/services/fundamentals.py` (add `FundamentalsService`)
- Modify: `src/investapp/config.py` (`fundamentals_enabled`), `src/investapp/app.py` (job), `.env.example`
- Modify: `tests/conftest.py` (`INVESTAPP_FUNDAMENTALS_ENABLED=0` in `_fast_test_defaults`)
- Test: `tests/test_fundamentals.py`

**Interfaces:**
- Consumes: `YahooFundamentalsProvider.fetch`, `FundamentalsSnapshot` (Task 4).
- Produces:
  - table `fundamentals_snapshots (symbol TEXT PRIMARY KEY, snapshot_json TEXT NOT NULL, content_hash TEXT NOT NULL, fetched_at TEXT NOT NULL)`
  - `AppRepository.upsert_fundamentals(snapshot: FundamentalsSnapshot) -> bool` — returns `True` when `content_hash` changed or the row is new.
  - `AppRepository.get_fundamentals(symbols: list[str]) -> dict[str, FundamentalsSnapshot]`
  - `AppRepository.get_fundamentals_by_sector(sector: str) -> list[FundamentalsSnapshot]`
  - `AppRepository.get_stale_fundamentals_symbols(symbols: list[str], max_age_days: int) -> list[str]` — missing or older than `max_age_days`.
  - `FundamentalsRefreshReport(fetched: int, changed: int, failed: list[str], skipped_fresh: int)` (model)
  - `FundamentalsService(repo, provider=None).refresh(symbols: list[str], max_age_days: int = 7, max_workers: int = 4) -> FundamentalsRefreshReport`
  - `FundamentalsService.default_symbols() -> list[str]` — holdings + watchlist + `hot` tier, stocks and ETFs only, de-duplicated.
  - `Settings.fundamentals_enabled: bool` from `INVESTAPP_FUNDAMENTALS_ENABLED` (default on; same parsing as `INVESTAPP_BACKFILL_ENABLED`).
  - APScheduler job id `refresh_fundamentals`, cron Sunday 07:30, `max_instances=1, coalesce=True`; skipped when disabled.

- [ ] **Step 1: Write the failing tests:**
  - `test_upsert_reports_change_only_on_new_hash`
  - `test_refresh_skips_fresh_symbols` (fresh row → provider not called; `skipped_fresh == 1`)
  - `test_refresh_continues_after_failure` (provider raises for `BAD`, returns a snapshot for `ENI.MI` → `failed == ["BAD"]`, `fetched == 1`) — Review Focus 3.
  - `test_default_symbols_include_holdings_and_hot_tier`
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** table, repo methods, service, setting, job and the conftest/env-example entries.
- [ ] **Step 4: Run** — `pytest tests/test_fundamentals.py tests/test_system.py -q` → pass.
- [ ] **Step 5: Commit** — `git commit -m "feat(fundamentals): stored snapshots and weekly refresh job"`

### Task 6: Quant signals

**Files:**
- Create: `src/investapp/services/quant_signals.py`
- Modify: `src/investapp/models.py` (`QuantSignal`, `QuantSignalSet`)
- Test: `tests/test_quant_signals.py`

**Interfaces:**
- Consumes: `AppRepository.get_price_history_bulk`, `get_fundamentals`, `get_fundamentals_by_sector`; `FundamentalsSnapshot`.
- Produces:
  - `QuantSignal(name: Literal["momentum", "quality", "value"], conviction: float | None, reason: str)` — `None` = abstain; else clamped to [-1, 1].
  - `QuantSignalSet(symbol: str, signals: list[QuantSignal], composite: float | None)` — mean of non-abstaining convictions, `None` if all abstain.
  - `momentum_signal(prices: list[float]) -> QuantSignal` — 6-month return skipping the latest 21 trading days: `r = prices[-22] / prices[-148] - 1`; needs ≥148 prices else abstain; `conviction = tanh(r / 0.20)`; reason `"6-month momentum {r:+.0%}"`.
  - `quality_signal(s: FundamentalsSnapshot) -> QuantSignal` — stocks only; components: `roe` (≥0.15 → +1, <0.05 → −1, else 0), `operating_margin` (≥0.15 → +1, <0.05 → −1, else 0), `debt_to_equity` (<50 → +1, >150 → −1, else 0); abstain if fewer than 2 available; conviction = mean.
  - `value_signal(s: FundamentalsSnapshot, peers: list[FundamentalsSnapshot]) -> QuantSignal` — uses `pe_forward` else `pe_trailing` (ignore ≤0); needs ≥5 same-sector peers with a P/E; percentile `p` of the asset among peers; `conviction = (50 - p) / 50`; reason names the sector and percentile.
  - `compute_quant_signals(symbols: list[str], repo: AppRepository) -> dict[str, QuantSignalSet]` — keys upper-cased; funds get momentum only.

- [ ] **Step 1: Write the failing tests:** momentum on a rising series (+30% → conviction ≈ tanh(1.5)); momentum abstains with 100 prices; quality all-good → 1.0, two missing → abstain; value cheapest of 6 peers → conviction 1.0, 4 peers → abstain; `compute_quant_signals` on a fund returns only momentum; composite of (+1, abstain, −0.5) == 0.25.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** per the Interfaces block (formulas above are the spec for this task).
- [ ] **Step 4: Run** — `pytest tests/test_quant_signals.py -q` → pass.
- [ ] **Step 5: Commit** — `git commit -m "feat(signals): momentum, quality and value quant signals"`

### Task 7: Quant signals in the fast ranking

**Files:**
- Modify: `src/investapp/services/recommendations.py` (`build_recommendations`, `_score_candidate`)
- Modify: `src/investapp/models.py` (`Recommendation.quant_signals`)
- Modify: `src/investapp/services/runtime.py` (~line 100, next to `trend_contexts`), `src/investapp/routers/recommendations.py` (~line 50)
- Test: `tests/test_recommendations_service.py`

**Interfaces:**
- Consumes: `compute_quant_signals`, `QuantSignalSet` (Task 6).
- Produces:
  - `build_recommendations(..., quant_signals: dict[str, QuantSignalSet] | None = None)` (new keyword, default `None`).
  - `_score_candidate(..., quant: QuantSignalSet | None = None)` adds `round(quant.composite * QUANT_MAX_POINTS)` with module constant `QUANT_MAX_POINTS = 8`, and appends each non-abstaining signal's `reason` to `reasons`.
  - `Recommendation.quant_signals: QuantSignalSet | None = None`.
  - Callers compute signals inside `try/except Exception` and pass `None` on failure (same pattern as `trend_contexts`).

- [ ] **Step 1: Write the failing tests:** composite `+1.0` → score +8 vs no signals; composite `-1.0` → −8; `None` → identical to today; reasons contain the momentum reason text.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** and wire both callers.
- [ ] **Step 4: Run the fast set** — `pytest tests/ -q` → all pass.
- [ ] **Step 5: Check in the running app**: Markets/Dashboard cards show the new reason lines for assets with history.
- [ ] **Step 6: Commit** — `git commit -m "feat(ranking): add quant signals as a capped score component"`

---

## Increment 2 — AI client, privacy rule, budget

### Task 8: Budget ledger and pricing

**Files:**
- Create: `src/investapp/services/ai_budget.py`
- Modify: `src/investapp/storage.py` (table + repo methods), `src/investapp/services/app_settings.py` (`_KEY_MAP`), `.env.example`
- Test: `tests/test_ai_budget.py`

**Interfaces:**
- Produces:
  - table `ai_usage (usage_id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT NOT NULL, tier INTEGER NOT NULL, job_type TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0, batch INTEGER NOT NULL DEFAULT 0, cost_usd REAL NOT NULL)`
  - `AppRepository.insert_ai_usage(row: AiUsage) -> None`, `AppRepository.sum_ai_cost(since_iso: str, tier: int | None = None) -> float`, `AppRepository.ai_cost_by_job_type(since_iso: str) -> dict[str, float]`
  - Model `AiUsage(tier: int, job_type: str, provider: Literal["anthropic", "local"], model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0, cache_write_tokens: int = 0, batch: bool = False, cost_usd: float)`
  - `ai_budget.PRICES_PER_MTOK: dict[str, tuple[float, float]]` with exactly the three models in Global Constraints.
  - `ai_budget.cost_usd(model, input_tokens, output_tokens, cache_read_tokens=0, cache_write_tokens=0, batch=False) -> float` — raises `UnknownModelPrice` for an unpriced model (never prices at 0 silently).
  - `class BudgetExceeded(Exception)`
  - `class AiBudget(repo, settings: AppSettingsService)`:
    - `monthly_cap() -> float`, `tier_cap(tier: int) -> float` (tier 3 = cap × `ai_tier3_share_pct`/100; tier 2 = the rest)
    - `remaining(tier: int) -> float` — `max(0, tier_cap - spent_this_month - reserved)` (calendar month, UTC)
    - `reserve(tier: int, estimate_usd: float) -> str` — under a process-wide `threading.Lock`; raises `BudgetExceeded` if `estimate_usd > remaining(tier)`; returns a reservation id.
    - `settle(reservation_id: str, usage: AiUsage) -> None` — releases the reservation and inserts the usage row.
    - `release(reservation_id: str) -> None` — on failure without usage.
  - Settings keys added to `_KEY_MAP` (env var, default): `ai_provider` (`INVESTAPP_AI_PROVIDER`, `"none"`), `anthropic_api_key` (`INVESTAPP_ANTHROPIC_API_KEY`, `""`), `ai_local_base_url` (`INVESTAPP_AI_LOCAL_BASE_URL`, `"http://localhost:11434/v1"`), `ai_local_model` (`INVESTAPP_AI_LOCAL_MODEL`, `""`), `ai_model_default` (`INVESTAPP_AI_MODEL_DEFAULT`, `"claude-sonnet-5-5"`), `ai_model_thorough` (`INVESTAPP_AI_MODEL_THOROUGH`, `"claude-opus-5-5"`), `ai_monthly_budget_usd` (`INVESTAPP_AI_MONTHLY_BUDGET_USD`, `"90"`), `ai_tier3_share_pct` (`INVESTAPP_AI_TIER3_SHARE_PCT`, `"0"`), `ai_share_portfolio_weights` (`INVESTAPP_AI_SHARE_PORTFOLIO_WEIGHTS`, `"0"`).

- [ ] **Step 1: Write the failing tests:**
  - `test_cost_sonnet`: 1,000,000 in + 100,000 out on `claude-sonnet-5-5` → `3.00`.
  - `test_cost_cache_and_batch`: 1M cache-read tokens on Opus → `0.40`; same as batch → `0.20`.
  - `test_unknown_model_raises`.
  - `test_tier_split`: cap 90, tier-3 share 20 → tier 2 = 72, tier 3 = 18.
  - `test_remaining_never_negative` (Review Focus 5): spent 50, cap lowered to 30 → `remaining(2) == 0` and `reserve(2, 0.01)` raises `BudgetExceeded`.
  - `test_concurrent_reservations_respect_cap` (Review Focus 4): remaining 1.00; two threads each `reserve(2, 0.80)` → exactly one succeeds.
  - `test_settle_records_usage_and_releases`.
  - `test_previous_month_spend_not_counted`.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** per the Interfaces block.
- [ ] **Step 4: Run** — `pytest tests/test_ai_budget.py -q` → pass.
- [ ] **Step 5: Commit** — `git commit -m "feat(ai): monthly budget ledger with tier shares and reservations"`

### Task 9: Privacy guard

**Files:**
- Create: `src/investapp/services/ai_privacy.py`
- Test: `tests/test_ai_privacy.py`

**Interfaces:**
- Produces:
  - `class PrivacyViolation(Exception)`
  - Model (in `models.py`) `AiRequest(tier: int, job_type: str, system: str, prompt: str, uses_portfolio_weights: bool = False, uses_personal_data: bool = False, model_role: Literal["default", "thorough"] = "default", max_output_tokens: int = 2000, effort: Literal["low", "medium", "high"] = "medium")`
  - `ai_privacy.forbidden_numbers(repo: AppRepository, profile_id: str = DEFAULT_PROFILE_ID) -> set[float]` — every holding quantity, entry price × quantity, current value, the profile's `lump_sum_amount` and `monthly_budget` (non-zero values only).
  - `ai_privacy.check_cloud_request(req: AiRequest, share_weights: bool, forbidden: set[float]) -> None` — raises `PrivacyViolation` when: `uses_personal_data`; or `uses_portfolio_weights and not share_weights`; or any forbidden number appears in `system + prompt` as an integer or 2-decimal string (match on number tokens, not substrings: `100` must not match `1000`).
  - Local requests skip this check entirely.

- [ ] **Step 1: Write the failing tests:** personal-data flag on cloud → raises; weights flag with sharing off → raises, with sharing on → passes; prompt containing a holding quantity `"37"` → raises; prompt containing `"370"` with forbidden `{37.0}` → passes; prompt containing `"1250.50"` with forbidden `{1250.5}` → raises; empty forbidden set → passes.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `pytest tests/test_ai_privacy.py -q` → pass.
- [ ] **Step 5: Commit** — `git commit -m "feat(ai): privacy guard for cloud AI payloads"`

### Task 10: AI client (Anthropic + local) behind the `ai` extra

**Files:**
- Create: `src/investapp/services/ai_client.py`
- Modify: `pyproject.toml` (`[project.optional-dependencies] ai = ["anthropic>=1,<2"]` — confirm the current 1.x release on PyPI and pin the range to it)
- Test: `tests/test_ai_client.py`

**Interfaces:**
- Consumes: `AiBudget.reserve/settle/release`, `cost_usd`, `BudgetExceeded` (Task 8); `AiRequest`, `check_cloud_request`, `forbidden_numbers`, `PrivacyViolation` (Task 9); `AppSettingsService`.
- Produces:
  - Model `AiResult(text: str, provider: str, model: str, input_tokens: int, output_tokens: int, cost_usd: float, stop_reason: str)`
  - `class AiNotConfigured(Exception)`, `class AiRefusal(Exception)`
  - `class AiClient(repo, settings, budget, anthropic_factory: Callable[[str], Any] | None = None, http_transport: httpx.BaseTransport | None = None)`
    - `is_configured() -> bool` — `ai_provider != "none"` and (anthropic: key set and `anthropic` importable; local: base URL and model set).
    - `estimate_cost(req: AiRequest, input_tokens: int) -> float` — uses `max_output_tokens` as the output estimate; 0 for local.
    - `complete(req: AiRequest, input_tokens_estimate: int) -> AiResult` — order: configured? → privacy check (cloud only) → `budget.reserve` → call → `budget.settle` with real usage (`release` on exception) → return. A `refusal` stop reason still settles usage, then raises `AiRefusal`.
  - Anthropic call: `client.beta.messages.create(model=…, max_tokens=req.max_output_tokens, system=req.system, messages=[{"role": "user", "content": req.prompt}], output_config={"effort": req.effort}, betas=["server-side-fallback-2026-07-01"], fallbacks="default")`; price the usage by `response.model` (a fallback may have served it). `anthropic` is imported lazily inside the factory so the core app never imports it.
  - Local call: `POST {ai_local_base_url}/chat/completions` with `{"model", "messages": [system, user], "max_tokens"}` via httpx; tokens from `usage`; cost 0; provider `"local"`.
- Model selection: `model_role="default"` → `ai_model_default`, `"thorough"` → `ai_model_thorough`; ignored for local (uses `ai_local_model`).

- [ ] **Step 1: Write the failing tests** (fake Anthropic object via `anthropic_factory`; `httpx.MockTransport` for local):
  - `test_not_configured_raises` when `ai_provider="none"`.
  - `test_anthropic_success_records_usage`: fake returns usage 1000/200 on `claude-sonnet-5-5` → `AiResult.cost_usd == 0.004`, one `ai_usage` row.
  - `test_fallback_model_priced_by_response_model`: response `model="claude-opus-5-5"` → priced at Opus rates.
  - `test_privacy_violation_blocks_before_spend`: no fake call made, no usage row, no reservation left.
  - `test_budget_exceeded_blocks_call`: no fake call made.
  - `test_refusal_settles_then_raises`.
  - `test_local_call_costs_zero_and_skips_privacy`: request with `uses_personal_data=True` succeeds on local.
  - `test_exception_releases_reservation`: fake raises → `remaining()` back to before.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `pytest tests/test_ai_client.py tests/test_ai_budget.py tests/test_ai_privacy.py -q` → pass; also run `pytest tests/ -q` in a venv **without** the `ai` extra installed → all pass.
- [ ] **Step 5: Commit** — `git commit -m "feat(ai): budget- and privacy-checked AI client for Anthropic and local models"`

### Task 11: AI status API, settings UI and spend meter

**Files:**
- Create: `src/investapp/routers/ai.py`; register in `src/investapp/app.py`
- Modify: `src/investapp/templates/index.html` (Settings: AI section; System page: spend meter)
- Test: `tests/test_routers_api.py`

**Interfaces:**
- Consumes: `AiClient`, `AiBudget`, `AppSettingsService` (Tasks 8–10).
- Produces:
  - `GET /api/ai/status` → `{"configured": bool, "provider": str, "model_default": str, "model_thorough": str, "monthly_cap": float, "spent_this_month": float, "remaining_tier2": float, "remaining_tier3": float, "by_job_type": {str: float}, "share_portfolio_weights": bool}` — never returns the API key.
  - `POST /api/ai/test` → runs `AiRequest(tier=2, job_type="connection_test", system="Reply with the single word OK.", prompt="OK?", max_output_tokens=16, effort="low")`; returns `{"ok": bool, "model": str, "cost_usd": float, "error": str | None}`. Errors (`AiNotConfigured`, `BudgetExceeded`, provider errors) return `ok=false` with the message, HTTP 200.
  - Settings UI fields: provider (none/anthropic/local), API key (password input; shows "set" when stored, never echoes it), local URL, local model, default and thorough models, monthly budget, tier-3 share %, "Share portfolio weights (percentages only) with cloud AI" checkbox with a one-line explanation; "Test connection" button that shows the cost first.
  - System page: "AI spend this month: $X of $Y" with a per-job-type list.

- [ ] **Step 1: Write the failing tests:** status with defaults → `configured=False`, `monthly_cap=90.0`, `remaining_tier2=90.0`, and the response body contains no key material even when a key is saved; `POST /api/ai/test` when not configured → `ok=False`.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** the router, register it, and add the UI.
- [ ] **Step 4: Check in the running app**: save settings, see the spend meter at $0 of $90, test connection with provider `none` shows the not-configured message.
- [ ] **Step 5: Run the fast set** — `pytest tests/ -q` → all pass.
- [ ] **Step 6: Commit** — `git commit -m "feat(ai): AI settings, status endpoint and spend meter"`

---

## Phase exit

- [ ] Full fast set green; `pytest -m integration tests/test_integration_network.py -k fundamentals` green once (network).
- [ ] Update `CLAUDE.md`: new services, tables, settings keys, job, test count.
- [ ] Update `docs/roadmap.md`: mark increments 0–2 done; write the Phase B plan (increments 3–4, 4a) next.
