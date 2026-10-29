# AI Tier — Phase B (Analysis and Sizing) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn Phase A's foundations into decision support: field-level privacy for prompts, AI persona analysts for stocks and a look-through analyst for ETFs with an append-only decision log (increment 3), a segment report with deterministic sizing inside caps (increment 4), and a portfolio assessment that proposes caps (increment 4a).

**Architecture:** A new package `src/investapp/services/analysis/` holds the analyst code (`base.py`, `personas.py`, `lookthrough.py`, `blend.py`, `runner.py`, `segments.py`), plus `services/sizing.py`, `services/caps.py` and `services/portfolio_assessment.py`. Prompts are built only via `services/ai_payload.py`, which drops fields marked personal. New tables live in `storage.py`, routes in `routers/ai.py`, UI in `templates/index.html`. Every AI call goes through `AiClient.complete` (Phase A).

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLite, APScheduler, httpx, pytest; optional `anthropic` (extra `ai`).

**Spec:** `docs/superpowers/specs/2026-10-29-ai-analysis-tier-design.md` (§4, §6, §8, §9, §12, §13, §13a, §14, §15 increments 3, 4, 4a).

## Global Constraints

- Core install unchanged: the app starts and all tests pass with no AI extra, no key and no network. AI features show "AI not configured" instead of failing.
- No test calls Yahoo, Anthropic or any network; AI tests use a fake `AiClient` or the Phase A `anthropic_factory`/`http_transport` injection.
- Every AI call goes through `AiClient.complete` (budget + privacy). Nothing else imports `anthropic`.
- Cloud payloads are built only by `ai_payload.public_view()`; personal fields never reach cloud prompt text (Task 1).
- Persona and assessment calls use `model_role="default"` (Sonnet 5.5), `effort="low"`, and JSON-only replies. A reply that cannot be parsed counts as an abstention with data gap `"unparseable_reply"`. It never crashes a batch.
- 5-step rating scale exactly: `Buy`, `Overweight`, `Hold`, `Underweight`, `Sell`. Blended conviction `c` maps to: `c ≥ 0.5` Buy; `0.15 ≤ c < 0.5` Overweight; `-0.15 < c < 0.15` Hold; `-0.5 < c ≤ -0.15` Underweight; `c ≤ -0.5` Sell.
- Balanced caps (default current caps): single stock 5%; sector/theme ETF or active fund 15%; broad world/region ETF no position cap; any one sector 30%; any one region 75%; non-base-currency exposure shown, not capped.
- Outer bounds (user-only; AI can never cross): single stock 10%; sector/theme ETF or fund 25%; sector 40%; region 85%.
- Cap changes: tightening applies immediately; loosening waits for user approval; every change is logged append-only with its reason.
- Sizing is deterministic code; the AI never outputs amounts. Money base: holdings value (base currency) + profile `lump_sum_amount` + `monthly_budget`.
- Every AI result shown in the UI shows its date, data gaps, cost, and the line "AI opinion, not advice". Stock results also show "Financials are dated by period end, not publication date."
- Shortlist size N default `20` (setting `ai_segment_shortlist_size`).
- Weekly analysis job: Sunday 08:30 (after `refresh_fundamentals` 07:30). Monthly assessment job: day 1, 08:00. Both are skipped when AI is not configured, and both stop cleanly on `BudgetExceeded`.
- Regional benchmarks for the decision log: `United States`→`SPY`, `Europe`→`EXSA.DE`, `Emerging Markets`→`EIMI.L`, `Asia`→`AAXJ`, anything else→`SWDA.L` (first matching region of the asset, in that order).
- Deliberate deferrals:
  - **Batch API (spec §9 "half price"):** persona calls are ~$0.01 each and mostly cache hits, so the saving is under ~$2/month. Revisit if spend shows it matters.
  - **Optional AI thesis for ETFs (§6.3):** the look-through analyst stays math-only.
  - **Yahoo topHoldings refinement of look-through exposure (§13):** v1 uses catalog region/sector tags.
- Test commands: focused `.venv/Scripts/python.exe -m pytest tests/<file> -q`; full fast set once per increment.
- Commit per task on `feature/ai-tier`; do not push.

## Review Focus

1. **A stock with almost no fundamentals** (EM gaps, a new listing): personas abstain or rate with visible gaps; the blend never treats abstentions as Hold votes → test in Task 4.
2. **The budget runs out mid-batch or mid-segment run**: completed views are kept, the run reports "stopped: budget" with progress, and nothing is half-written → test in Task 6.
3. **Holding with no price or no FX rate when sizing**: sizing falls back to "no suggestion — missing price/FX" rather than a wrong amount → test in Task 8.
4. **AI proposes a cap outside the outer bounds, or loosens and tightens in the same proposal**: it is clamped to the bounds; each cap is decided separately → test in Task 10.
5. **Portfolio assessment with weights sharing off and no local model**: refused before any spend, with a clear message saying how to enable it → test in Task 11.

---

## Increment 3 prerequisite — Field-level privacy

### Task 1: Personal-field marking and `public_view`; context-aware backstop

**Files:**
- Create: `src/investapp/services/ai_payload.py`
- Modify: `src/investapp/models.py` (mark personal fields), `src/investapp/services/ai_privacy.py`
- Test: `tests/test_ai_payload.py`, `tests/test_ai_privacy.py`

**Interfaces:**
- Produces:
  - `models.PERSONAL = {"personal": True}`: the marker, applied as `Field(..., json_schema_extra=PERSONAL)` on:
    - `EnrichedHolding`: `quantity`, `entry_price`, `cost_basis`, `current_value`, `unrealized_pnl`, `unrealized_pnl_pct`, `purchase_date`
    - `PortfolioSummary`: `total_cost_basis`, `total_current_value`, `total_unrealized_pnl`, `total_unrealized_pnl_pct`
    - `AllocationBucket`: `market_value`, `cost_basis`
    - `AllocationBreakdown`: `total_market_value`
    - `UserProfile`: `lump_sum_amount`, `monthly_budget`
  - `ai_payload.public_view(obj: BaseModel | list | dict, cloud: bool) -> dict | list` — recursively dumps models (`mode="json"`), dropping fields whose `json_schema_extra` has `personal=True` when `cloud` is true. Dicts and lists are walked; plain values pass through.
  - `ai_payload.render(view: dict | list) -> str` — `json.dumps(view, sort_keys=True, separators=(",", ":"))` (deterministic, so it can be used as a cache key).
  - `ai_privacy.check_cloud_request(req, share_weights, forbidden, held_symbols: set[str] = frozenset())` — new last parameter. Whole numbers under 100 now count as a leak only when they appear within 24 characters of a held symbol (case-insensitive) or of one of the words `shares`, `share`, `units`, `unit`, `qty`, `quantity`, `pcs`. All other matching is unchanged.
  - `ai_privacy.held_symbols(repo, profile_id=DEFAULT_PROFILE_ID) -> set[str]` — symbols with holding metadata.
  - `AiClient.complete` passes `held_symbols(repo)` to the check.

- [ ] **Step 1: Write failing tests:**
  - `test_public_view_drops_personal_fields`: an `EnrichedHolding` gives a view without `quantity` and `cost_basis`, but with `symbol` and `regions`.
  - `test_public_view_keeps_all_for_local` (`cloud=False`).
  - `test_public_view_nested`: a `PortfolioSummary` with holdings has no personal fields at any depth.
  - `test_render_is_deterministic`: two dicts with the same content in different key order render identically.
  - `test_small_quantity_near_symbol_blocked`: holding `VWCE.DE` qty 7, prompt `"VWCE.DE: 7 units"` → raises.
  - `test_small_number_elsewhere_allowed`: same holding, prompt `"Q3 margin 7%"` → passes.
  - `test_small_number_near_unit_word_blocked`: `"I own 7 shares"` → raises.
  - Existing ai_privacy tests stay green; update `test_small_numbers…` from the Phase A ruling to the new rule.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** per the Interfaces block; update `CLAUDE.md`'s privacy line to describe the field marking and the context rule.
- [ ] **Step 4: Run** — `pytest tests/test_ai_payload.py tests/test_ai_privacy.py tests/test_ai_client.py -q` → pass; then the full fast set.
- [ ] **Step 5: Commit** — `feat(ai): field-level personal marking, public_view and context-aware privacy backstop`

---

## Increment 3 — Analysts and decision log

### Task 2: Decision log table and analyst interface

**Files:**
- Create: `src/investapp/services/analysis/__init__.py`, `src/investapp/services/analysis/base.py`
- Modify: `src/investapp/models.py`, `src/investapp/storage.py`
- Test: `tests/test_analysis_base.py`

**Interfaces:**
- Produces:
  - Models:
    - `AnalystView(analyst: str, symbol: str, as_of: str, conviction: float | None, abstained: bool, thesis: str, horizon_days: int, data_gaps: list[str] = [], model: str | None = None, cost_usd: float = 0.0, cache_key: str | None = None)`
    - `BlendedView(symbol: str, as_of: str, rating: Literal["Buy","Overweight","Hold","Underweight","Sell"] | None, conviction: float | None, horizon_days: int | None, views: list[AnalystView], data_gaps: list[str])` — `rating=None` when every analyst abstained.
  - Table `ai_decisions (decision_id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, symbol TEXT NOT NULL, source TEXT NOT NULL, rating TEXT, conviction REAL, horizon_days INTEGER, thesis TEXT NOT NULL DEFAULT '', price_at_decision REAL, price_currency TEXT, benchmark TEXT NOT NULL, benchmark_price REAL, model TEXT, prompt_version TEXT, cache_key TEXT, data_gaps_json TEXT NOT NULL DEFAULT '[]', cost_usd REAL NOT NULL DEFAULT 0, settled_at TEXT, excess_return REAL)` + index on `(cache_key)` and `(symbol, created_at)`.
  - `AppRepository.insert_ai_decision(row: dict) -> int`, `AppRepository.latest_decision_by_cache_key(cache_key: str) -> dict | None`, `AppRepository.latest_decisions(symbols: list[str], source: str | None = None) -> dict[str, dict]` (latest per symbol). No update or delete methods: the log is append-only (the Phase C settlement fills `settled_at`/`excess_return` via its own method).
  - `analysis.base.Analyst` (ABC): `name: str`, `horizon_days: int`, `prompt_version: str`, `analyse(symbol: str, snapshot: FundamentalsSnapshot, context: AnalysisContext) -> AnalystView`.
  - `analysis.base.benchmark_for(regions: list[str]) -> str` per the Global Constraints mapping.
  - `analysis.base.AnalysisContext(repo, client: AiClient | None, as_of: str)` (dataclass).
- [ ] **Step 1: Write failing tests:** decision insert then lookup by cache key; `latest_decisions` returns the newest row per symbol; `benchmark_for(["Europe","Global"]) == "EXSA.DE"`, `benchmark_for([]) == "SWDA.L"`; `AppRepository` has no method named `update_ai_decision` or `delete_ai_decision`.
- [ ] **Step 2: Run, verify they fail. Step 3: Implement. Step 4: Run, pass.**
- [ ] **Step 5: Commit** — `feat(analysis): decision log and analyst interface`

### Task 3: Persona analysts

**Files:**
- Create: `src/investapp/services/analysis/personas.py`
- Modify: `THIRD_PARTY_NOTICES.md` (create if missing: ai-hedge-fund MIT attribution)
- Test: `tests/test_personas.py`

**Interfaces:**
- Consumes: `Analyst`, `AnalystView`, `AnalysisContext` (Task 2); `public_view`, `render` (Task 1); `AiClient.complete`, `AiRequest`, `BudgetExceeded`, `AiRefusal`, `AiNotConfigured`.
- Produces:
  - `PersonaAnalyst(Analyst)` instances `QUALITY` (name `quality_compounder`, horizon 252), `DEEP_VALUE` (name `deep_value`, horizon 252) and `GARP` (name `garp`, horizon 126), all with `prompt_version="v1"`. System prompts are adapted from ai-hedge-fund's Buffett, Graham and Lynch personas, described by investing style with no real person's name. The reply schema is exact: `{"signal": "bullish"|"bearish"|"neutral", "confidence": 0-100, "reasoning": "<2-4 sentences>"}`.
  - `personas.snapshot_prompt(snapshot: FundamentalsSnapshot) -> str` — `render(public_view(snapshot, cloud=True))` with `fetched_at` removed (so the cache key only changes when the data changes).
  - `personas.cache_key(analyst, model: str, snapshot) -> str` — sha256 of `analyst.name|prompt_version|model|snapshot.content_hash`.
  - `PersonaAnalyst.analyse(...)`:
    - Funds abstain (`data_gaps=["not_a_stock"]`).
    - Cache hit (`latest_decision_by_cache_key`): returns that view with `cost_usd=0`, and no new decision row is written.
    - Otherwise: call `complete` (tier 2, job_type `persona:<name>`, `max_output_tokens=600`, input estimate `len(prompt)//3 + 800`). Map signal and confidence to conviction (bullish `+c/100`, bearish `-c/100`, neutral `0`). Write one `ai_decisions` row (source = analyst name) with price and benchmark price from the latest snapshots. Return the view.
    - Unparseable reply: abstain with `"unparseable_reply"`; usage stays recorded by the client.
    - `BudgetExceeded`, `AiNotConfigured`: re-raised for the runner to handle.
- [ ] **Step 1: Write failing tests** with a fake client returning canned text:
  - bullish 80 → conviction 0.8 and one decision row
  - same snapshot again → cache hit, no client call, no new row
  - changed `content_hash` → new call
  - garbage reply → abstained with `"unparseable_reply"`
  - fund snapshot → abstain without a call
  - the prompt sent contains no `fetched_at` and no personal field
- [ ] **Step 2–4: Fail, implement, pass.**
- [ ] **Step 5: Commit** — `feat(analysis): persona analysts with cached views`

### Task 4: ETF look-through analyst and blend

**Files:**
- Create: `src/investapp/services/analysis/lookthrough.py`, `src/investapp/services/analysis/blend.py`
- Test: `tests/test_lookthrough_blend.py`

**Interfaces:**
- Consumes: `latest_decisions`, `get_fundamentals`, `compute_quant_signals` (Phase A Task 6), the catalog (`load_catalog`) for `ter_pct`.
- Produces:
  - `LookThroughAnalyst(Analyst)`: name `etf_lookthrough`, horizon 252, `prompt_version="m1"`. Math only, no AI call. Conviction is the weight-averaged composite of the top holdings' latest blended convictions (from `latest_decisions(source="blend")`), falling back to their quant composite. It needs coverage of at least 30% of the holdings' weight, otherwise it abstains with `"low_holdings_coverage"`. Penalties (subtracted, then clamped to [-1, 1]): TER above 0.50% → `-0.2`; total assets below 100M → `-0.1`. The thesis is a template listing coverage %, the top contributors and the penalties. It writes one `ai_decisions` row per run (source `etf_lookthrough`, cost 0).
  - `blend.blend(symbol: str, views: list[AnalystView], as_of: str) -> BlendedView` — mean of non-abstaining convictions; rating per the Global Constraints thresholds; `horizon_days` = median of non-abstaining horizons; `data_gaps` = sorted union; `rating=None` if all abstain.
  - `blend.record_blend(repo, blended: BlendedView, price_info) -> int` — writes a `source="blend"` decision row.
- [ ] **Step 1: Write failing tests:**
  - blend of (+0.8, abstain, +0.4) → conviction 0.6, rating Buy (Review Focus 1)
  - all abstain → `rating None`
  - threshold edges (0.5, 0.15, -0.15, -0.5) map exactly per the Global Constraints
  - look-through: an ETF whose holdings cover 40% with blended +0.5 and TER 0.6% → conviction 0.3
  - coverage 20% → abstain
- [ ] **Step 2–4: Fail, implement, pass.**
- [ ] **Step 5: Commit** — `feat(analysis): ETF look-through analyst and conviction blend`

### Task 5: Analysis runner, pinned segments and weekly job

**Files:**
- Create: `src/investapp/services/analysis/runner.py`, `src/investapp/services/analysis/segments.py`
- Modify: `src/investapp/services/app_settings.py` (`ai_pinned_segments` default `"[]"`, `ai_segment_shortlist_size` default `"20"`), `src/investapp/app.py` (job), `tests/conftest.py` (no job in tests)
- Test: `tests/test_analysis_runner.py`

**Interfaces:**
- Consumes: Tasks 2–4; `AppRepository.get_latest_snapshot` (recommendation snapshot); the watchlist and holding metadata.
- Produces:
  - Model `Segment(asset_type: str | None = None, sector: str | None = None, region: str | None = None, index: str | None = None)` (in models.py; same values as the Markets Explorer filters).
  - `segments.shortlist(repo, segment: Segment, n: int) -> list[str]`: the top-`n` symbols of the latest recommendation snapshot that match the segment (asset type by membership of `asset_type`/`asset_categories`; sector, region and index via the catalog tags and `asset_index_memberships`), plus every held symbol in the segment, de-duplicated, in rank order.
  - Model `AnalysisRunReport(run_id: str, symbols: int, analysed: int, cache_hits: int, abstained: int, cost_usd: float, status: Literal["done","stopped_budget","not_configured","error"], message: str = "")`.
  - `runner.analyse_symbols(repo, client, symbols: list[str], on_progress: Callable[[int,int], None] | None = None) -> tuple[dict[str, BlendedView], AnalysisRunReport]`:
    - per symbol: stocks → the three personas; ETFs/funds → look-through; then blend and `record_blend`
    - processes stocks before ETFs (look-through reads the stocks' blends)
    - on `BudgetExceeded`, stops and returns status `stopped_budget` with everything finished so far kept
    - a missing fundamentals snapshot gives an abstaining view with `"no_fundamentals"` and no call
  - `runner.weekly_symbols(repo) -> list[str]` — holdings + watchlist + shortlists of every pinned segment.
  - Job `weekly_ai_analysis`: cron Sunday 08:30, `max_instances=1, coalesce=True`, skipped when `not client.is_configured()`; logs the report.
- [ ] **Step 1: Write failing tests:**
  - budget exhausted after 2 calls → status `stopped_budget`, earlier blends recorded (Review Focus 2)
  - not configured → `not_configured` with no calls
  - shortlist includes a held symbol outside the top N
  - ETFs analysed after stocks
  - pinned segments parsed from settings JSON, with invalid JSON → `[]`
- [ ] **Step 2–4: Fail, implement, pass.** **Step 5: Commit** — `feat(analysis): runner, segment shortlists and weekly job`

---

## Increment 4 — Segment report and sizing

### Task 6: Caps store and sizing service

**Files:**
- Create: `src/investapp/services/caps.py`, `src/investapp/services/sizing.py`
- Modify: `src/investapp/storage.py` (table), `src/investapp/models.py`
- Test: `tests/test_caps_sizing.py`

**Interfaces:**
- Produces:
  - Cap keys (exact): `single_stock`, `sector_fund`, `sector`, `region`.
  - `caps.BALANCED = {"single_stock": 0.05, "sector_fund": 0.15, "sector": 0.30, "region": 0.75}`; `caps.OUTER_DEFAULT = {"single_stock": 0.10, "sector_fund": 0.25, "sector": 0.40, "region": 0.85}`. Outer bounds are settings `cap_outer_<key>`, user-editable.
  - Table `cap_changes (change_id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, cap_key TEXT NOT NULL, old_value REAL NOT NULL, new_value REAL NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL, decided_at TEXT)`, where `status` ∈ `applied | pending | approved | rejected` and `source` ∈ `default | ai_assessment | user`. Append-only, except that a pending row's decision is recorded by inserting a new `approved`/`rejected` row that references the old one (`reason` gives the change id).
  - `caps.current_caps(repo, settings) -> dict[str, float]`: the latest `applied`/`approved` value per key, else `BALANCED`, always clamped to the outer bounds.
  - `caps.asset_cap_key(asset: AssetCandidate) -> str | None`: stock → `single_stock`; ETF/fund with a single sector or theme that isn't broad → `sector_fund`; broad world/region ETF (sector tags empty or containing `diversified`/`broad`) → `None` (no position cap).
  - Model `SizingSuggestion(symbol: str, action: Literal["buy","trim","hold","none"], amount: float | None, currency: str, resulting_weight_pct: float | None, horizon_days: int | None, limiting_cap: str | None, notes: list[str])`.
  - `sizing.suggest(view: BlendedView, asset: AssetCandidate, portfolio: PortfolioSummary, allocation: AllocationBreakdown, profile: UserProfile, caps: dict[str,float]) -> SizingSuggestion`. The algorithm is the spec for this task:
    - `deployable = profile.lump_sum_amount + profile.monthly_budget`; `total = allocation.total_market_value + deployable`.
    - `risk_factor`: conservative 0.6, balanced 0.8, growth 1.0, aggressive 1.0.
    - Buy/Overweight: `position_cap = caps[asset_cap_key]` (1.0 if None). `target_w = position_cap × (1.0 if Buy else 0.6) × risk_factor`. `room = target_w × total − current_value`. Also limit `room` by the remaining room under `sector` and `region` for every tag of the asset, with even split across multi-tag assets as in allocation. Then `amount = clamp(room, 0, deployable)`, rounded down to a whole unit of currency. The note names the binding cap as `limiting_cap`. `amount == 0` → action `hold` with the reason.
    - Underweight/Sell on a held asset: `amount = current_value × (0.5 if Underweight else 1.0)`, action `trim`.
    - Hold, or rating None → `hold`/`none` with amount None.
    - Missing price or FX for the asset or any holding it depends on (`portfolio.unconverted_symbols`) → action `none`, note `"missing price or exchange rate"` (Review Focus 3).
    - Asset currency ≠ base → note `"currency risk: <CUR>"`.
- [ ] **Step 1: Write failing tests:**
  - stock Buy, balanced risk, empty portfolio, deployable 10,000 → buys up to 5%×0.8 of (0+10,000) = 400
  - region cap binding → `limiting_cap == "region"`
  - broad ETF Buy → no position cap, limited by deployable
  - Sell on a held 2,000 → trim 2,000
  - unconverted holding → action `none`
  - USD asset with EUR base → currency note
  - `current_caps` with an applied AI row at 0.04 → `single_stock` 0.04; with outer `single_stock` 0.03 → clamped to 0.03
- [ ] **Step 2–4: Fail, implement, pass.** **Step 5: Commit** — `feat(sizing): caps store and deterministic sizing`

### Task 7: Segment analysis API and AI views on cards

**Files:**
- Modify: `src/investapp/routers/ai.py`, `src/investapp/models.py` (`Recommendation.ai_view: BlendedView | None`, `Recommendation.ai_sizing: SizingSuggestion | None`), `src/investapp/routers/recommendations.py`, `src/investapp/services/runtime.py`
- Test: `tests/test_routers_api.py`, `tests/test_analysis_runner.py`

**Interfaces:**
- Consumes: Tasks 5–6.
- Produces:
  - `POST /api/ai/segments/estimate` body `Segment` → `{"symbols": [...], "uncached_calls": int, "estimated_cost_usd": float, "remaining_usd": float}`. Uncached = persona cache misses; estimate = Σ `client.estimate_cost`.
  - `POST /api/ai/segments/run` body `Segment` → `{"job_id": str}`. Runs `analyse_symbols` in one daemon thread, at most one AI job at a time (409 if one is running). Progress is kept in memory.
  - `GET /api/ai/jobs/{job_id}` → `{"status": "running"|"done"|"stopped_budget"|"not_configured"|"error", "done": int, "total": int, "report": AnalysisRunReport | null, "result": SegmentReport | null}`.
  - Model `SegmentReport(segment: Segment, generated_at: str, rows: list[SegmentRow], consider_buying: list[str], consider_trimming: list[str], cost_usd: float)`. `SegmentRow(symbol, name, asset_type, rating, conviction, views: list[AnalystView], horizon_days, sizing: SizingSuggestion | None, key_risk: str, data_gaps: list[str], held: bool)`:
    - `key_risk` is the first sentence of the most bearish non-abstaining view's thesis.
    - `consider_buying` holds Buy/Overweight rows with amount > 0.
    - `consider_trimming` holds held Underweight/Sell rows.
  - Recommendation cards get `ai_view` (latest blend from `latest_decisions(source="blend")`, if younger than 30 days) and `ai_sizing`. No AI call happens during ranking.
- [ ] **Step 1: Write failing tests:**
  - estimate with a fake client reports uncached count and cost, and makes no calls
  - run then poll to `done` with a fake client → report rows sorted by conviction
  - a second concurrent run → 409
  - not configured → job status `not_configured`
  - recommendation preview includes `ai_view` when a recent blend exists, and `null` when it's older than 30 days
- [ ] **Step 2–4: Fail, implement, pass.** **Step 5: Commit** — `feat(ai): segment analysis jobs and AI views on recommendations`

### Task 8: Segment report and AI view UI

**Files:**
- Modify: `src/investapp/templates/index.html`
- Test: `tests/test_routers_api.py` (served page contains the new containers); manual check in the running app

**Interfaces:**
- Consumes: the Task 7 endpoints.
- Produces (layout left to the implementer, following existing card and modal patterns; every API string through `_esc`):
  - **Markets Explorer filter bar:** a button "🧠 Analyse this segment". It turns the current filters (type, sector, region, index) into a `Segment`, calls estimate, and shows a confirm: `"Analyse {n} assets · ~${cost} · ${remaining} left this month"`. On confirm it runs, shows a progress bar via polling (2 s), then renders the report panel.
  - **Report panel:** a table (asset, rating pill, analyst convictions, horizon, suggested amount + resulting %, key risk, data gaps), "Consider buying" and "Consider trimming" lists, a cost line, and the two fixed notes from the Global Constraints.
  - **"📌 Pin this segment"** in the report panel: appends the `Segment` to `ai_pinned_segments` via `POST /api/config` (no duplicates). The Settings AI section lists pinned segments with a remove button.
  - **Asset cards with `ai_view`:** an "AI view" badge (rating + age in days). Cards with `ai_sizing` show the AI suggestion instead of the PAC/lump-sum advice block. Cards without it keep today's advice.
- [ ] **Step 1: Write failing test** `test_markets_page_has_segment_analysis_button` (served HTML contains `id="segment-analyse-btn"` and `id="segment-report"`).
- [ ] **Step 2–3: Fail, implement.**
- [ ] **Step 4: Check in the running app** with a fake configured state (local provider pointing to a dummy URL is fine for the estimate/confirm path, or provider `none` for the not-configured message).
- [ ] **Step 5: Full fast set; commit** — `feat(ui): segment analysis report and AI view badges`

---

## Increment 4a — Portfolio assessment and AI-proposed caps

### Task 9: Market context builder

**Files:**
- Create: `src/investapp/services/market_context.py`
- Test: `tests/test_market_context.py`

**Interfaces:**
- Consumes: `MacroService.get_context()`, `get_price_history_bulk`, `get_fundamentals_by_sector` / stored snapshots, benchmark symbols from `benchmark_for`.
- Produces: `market_context.build(repo) -> dict` with keys:
  - `"macro"`: list of `{name, value, unit, as_of}` from MacroService
  - `"regions"`: `{region: {"benchmark": sym, "return_3m": float|None, "return_12m": float|None}}` for the 4 benchmark regions, from stored price history
  - `"valuations"`: `{region: {"median_pe": float|None, "n": int}}` from stored fundamentals
  Public data only; no network calls of its own.
- [ ] **Step 1–5:** tests: missing history → `None` returns; median P/E ignores ≤0 and None; macro failure → `"macro": []`. Commit — `feat(ai): market context for portfolio assessment`

### Task 10: Cap proposals: apply, pend, approve, reject

**Files:**
- Modify: `src/investapp/services/caps.py`, `src/investapp/routers/ai.py`
- Test: `tests/test_caps_sizing.py`, `tests/test_routers_api.py`

**Interfaces:**
- Produces:
  - Model `CapProposal(cap_key: str, value: float, reason: str)`.
  - `caps.apply_proposals(repo, settings, proposals: list[CapProposal], source: str) -> list[dict]`: for each proposal, independently:
    - unknown key → skipped with note
    - value clamped to `[0.0, outer bound]`
    - `< current` → inserted `applied`
    - `> current` → inserted `pending`
    - equal → skipped
    Returns the inserted rows (Review Focus 4).
  - `caps.decide(repo, change_id: int, approve: bool) -> dict`. Only a `pending` row can be decided; it inserts an `approved`/`rejected` row. Approving re-clamps to the current outer bound.
  - `GET /api/ai/caps` → `{"current": {...}, "outer": {...}, "pending": [...], "history": [last 20]}`; `POST /api/ai/caps/{change_id}/approve`, `POST /api/ai/caps/{change_id}/reject`; `PUT /api/ai/caps/outer` body `{key: value}` (user edits outer bounds; values in (0, 1]).
- [ ] **Step 1–5:** tests:
  - tighten applies
  - loosen pends
  - a proposal above outer is clamped and then pends
  - a mixed proposal list → each decided separately
  - approving a pending row changes `current_caps`
  - rejecting doesn't
  - deciding an applied row → error
  - an outer bound lowered below the current cap → `current_caps` clamps
  Commit — `feat(caps): AI cap proposals with approval for loosening`

### Task 11: Portfolio assessment service, API, monthly job

**Files:**
- Create: `src/investapp/services/portfolio_assessment.py`
- Modify: `src/investapp/routers/ai.py`, `src/investapp/app.py`, `src/investapp/storage.py` (table), `src/investapp/models.py`
- Test: `tests/test_portfolio_assessment.py`

**Interfaces:**
- Consumes: `public_view` (weights only), `market_context.build`, `caps.current_caps`/`apply_proposals`, `AiClient`, `PortfolioService.get_allocation_breakdown`.
- Produces:
  - Weights payload: `{"by_asset": {symbol: pct}, "by_region": ..., "by_sector": ..., "by_asset_type": ..., "by_currency": ...}`. Percentages only, computed from the allocation breakdown; `AiRequest(uses_portfolio_weights=True)`.
  - Profile payload: `public_view(profile, cloud=True)` minus notification preferences.
  - Refusal before any spend when the provider is cloud and `ai_share_portfolio_weights != "1"`: raises `PrivacyViolation` with the message `"Portfolio assessment needs 'Share portfolio weights' turned on in Settings, or a local model."` (Review Focus 5).
  - Reply schema (exact keys): `{"diagnosis": str, "scores": {"diversification": 1-5, "concentration": 1-5, "currency_balance": 1-5, "risk_fit": 1-5, "market_exposure": 1-5}, "proposed_caps": [{"cap_key", "value", "reason"}], "rebalancing": [{"area": str, "direction": "increase"|"decrease", "target_pct": float, "reason": str}]}`. Unparseable → stored with status `unparseable` and no cap changes.
  - Table `portfolio_assessments (assessment_id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, status TEXT NOT NULL, result_json TEXT, model TEXT, cost_usd REAL NOT NULL DEFAULT 0)`.
  - `PortfolioAssessmentService.run(repo, client, settings) -> PortfolioAssessment` (model with the reply fields + `assessment_id`, `created_at`, `cost_usd`, `cap_changes: list[dict]`, `rebalancing_amounts: list[dict]`). After the call: `apply_proposals(..., source="ai_assessment")`. Rebalancing amounts are computed locally: `target_pct/100 × total − current area value`, capped by deployable money for increases.
  - `POST /api/ai/assessment/estimate`, `POST /api/ai/assessment/run` (job, same job store as Task 7), `GET /api/ai/assessment/latest`.
  - Job `monthly_portfolio_assessment`: cron day 1 at 08:00, skipped when not configured or when sharing is off with a cloud provider.
- [ ] **Step 1–5:** tests with a fake client:
  - refuses when sharing is off (no call, no reservation)
  - the payload contains percentages and no personal values (assert via the captured prompt and `forbidden_numbers`)
  - proposals routed to `apply_proposals`
  - rebalancing amounts computed locally
  - unparseable reply stored, no cap changes
  Commit — `feat(ai): portfolio assessment with AI-proposed caps`

### Task 12: Portfolio assessment and caps UI; docs

**Files:**
- Modify: `src/investapp/templates/index.html`, `CLAUDE.md`, `docs/roadmap.md`
- Test: `tests/test_routers_api.py` (served page has `id="assessment-card"` and `id="caps-panel"`); manual check

**Interfaces:**
- Consumes: the Tasks 10–11 endpoints.
- Produces:
  - **Portfolio page "🩺 Portfolio assessment" card:**
    - a run button with estimate and confirm (same pattern as Task 8)
    - when sharing is off, the button explains how to enable it
    - the latest result: date, cost, diagnosis, five score bars, rebalancing ideas with local amounts, and the two fixed notes
  - **Caps panel:**
    - current caps vs outer bounds
    - pending loosenings with Approve/Reject buttons
    - the last 20 changes with reasons
    - outer bounds editable (user only)
  - `CLAUDE.md`: new services, tables, endpoints and jobs; the test count.
  - `docs/roadmap.md`: Phase B marked done.
- [ ] **Step 1–5:** failing served-page test → implement → manual check → full fast set → commit `feat(ui): portfolio assessment and caps panel`

---

## Phase exit

- [ ] Full fast set green.
- [ ] Write the Phase C plan (TradingAgents deep dive, scorecard settlement) next.

---

## Amendments after wave-0 review (binding — override the task text above)

Review IDs: `A*` = Phase A code review, `B*` = this plan's review. Each line is a ruling.

**Wave 1 (before Phase B tasks) — Phase A fixes, one agent:**
- A2: only the network call sits inside the try/release; parsing happens after it. A parse failure settles the estimated usage, then re-raises.
- A3: a fallback to an unpriced model keeps `model=served` and is priced at the highest known output price.
- A5: `kind="fund"` when `fundProfile is not None` or holdings exist.
- A6: `input_tokens_estimate` is optional on `estimate_cost`/`complete` (default `(len(system)+len(prompt))//3 + 200`).
- A8: move `QuantSignal`/`QuantSignalSet` above `Recommendation` and drop the string forward-ref.
- A9: add `AppSettingsService.get_bool(key)` / `get_float(key, default)` and use them in ai_client, routers/ai and ai_budget. The budget default lives only in `_KEY_MAP`. `GET /api/config` also returns `secret_keys: [...]`, and the JS uses that list instead of its own copy.
- A10: call `is_configured()` once.
- A13: quant signals query with the original symbols and key the results by upper case.
- A4 (partial): minor-unit map `{GBp: GBP, GBX: GBP, ZAc: ZAR, ILA: ILS}`, divided by 100. The Portfolio page labels cost basis "at today's exchange rate". Storing the entry-date FX rate is deferred to Phase C.
- A14: at startup, when `fundamentals_snapshots` is empty and fundamentals are enabled, run one refresh in a daemon thread.
- Dockerfile installs `.[ai]`.
- Secrets: a "clear" control per secret input sends `""`.
- Not adopted:
  - A11 (FX refresh in the cycle): the Phase A cooldown already removes the per-request cost.
  - A12: measured at 0.5 s, keep.

**Task 1 (replaced; rulings on B7 + A1):**
- Field-level, **fail-closed allow-lists**, not deny-markers:
  - `ai_payload.profile_view(profile) -> dict` exposes only `risk_tolerance`, `investment_horizon`, `objectives`, `trading_style`, `preferred_regions`, `preferred_sectors`, `excluded_sectors`, `preferred_assets`, `dividend_preference`, `esg_preference`, `base_currency`, `suitability_profile`.
  - `ai_payload.snapshot_view(snapshot) -> dict` is the snapshot without `fetched_at`, `content_hash` and `data_gaps` (B5).
  - `ai_payload.weights_view(summary, allocation) -> dict` returns percentages only (see B9).
  - Keep `render`. No `PERSONAL` markers and no recursive `public_view`.
- A test asserts that a new field added to `UserProfile` does not appear in `profile_view` (fail-closed).
- `forbidden_numbers` is built from `PortfolioService().get_portfolio_summary()` (A1). It covers:
  - each holding's quantity, cost_basis, current_value and P&L
  - the totals
  - native `entry_price×qty` and `price×qty` after minor-unit normalisation
  - the lump sum and the monthly budget
- Context-aware backstop as specified. The parameter is named `held`, the helper `held_symbols()`, and `AiClient.complete` passes it.

**Task 2:** decision rows carry `cache_key` for every source (B13). Drop the can't-fail test (B16).

**Task 3:**
- (B1) The cache key uses `snapshot_filings_hash(snapshot)`: sha256 over `annual`, `quarterly`, `sector`, `industry`, and the non-price metrics (`roe, gross_margin, operating_margin, profit_margin, debt_to_equity, current_ratio, revenue_growth, earnings_growth, free_cash_flow`). Test: snapshots that differ only in `pe_trailing`/`market_cap` give a cache hit.
- (B4) `AiRefusal`, `PrivacyViolation` and any other exception → abstain with gap `ai_refused` / `privacy_block` / `ai_error`, and write **no** decision row. `unparseable_reply` also writes no row, so the next run retries. `BudgetExceeded` and `AiNotConfigured` are re-raised.
- The prompt uses `snapshot_view`.
- The MIT attribution goes in the personas.py docstring too.

**Task 4 (B14, B13):**
- Coverage = Σ weights of top holdings with a view ÷ Σ weights of all listed top holdings. Abstain below 30%.
- Holding symbols are matched against the catalog by exact symbol, then by `symbol.split(".")[0]` among catalog symbols. Unmatched holdings count as uncovered.
- TER: catalog `ter_pct` is in percent; otherwise `fund.expense_ratio×100`. Penalty when > 0.50.
- Routing uses `snapshot.kind`; with no snapshot, catalog `asset_type`.
- Concentration and profile fit (§6.3) are deferred.
- Blend and look-through rows get a `cache_key` (sha256 of sorted member view keys + convictions); the insert is skipped on a match.

**Task 5:** `AnalysisRunReport` drops `run_id`. Runs take the module-level AI job slot (Task 7).

**Benchmarks (B6), replacing the Global Constraints mapping:**
- `United States`→`CSPX.L`, `Europe`→`EXSA.DE`, `Emerging Markets`→`EIMI.L`, anything else→`SWDA.L`.
- The first match in that mapping order wins.
- A test asserts every benchmark is in a curated CSV.

**Task 6 sizing (B2, B3, B11, B8, B17):**
- The sector cap ignores the tags `diversified`, `broad`, `Unknown` and `multi-sector`. The region cap ignores `Global` and `Unknown`.
- ETF sector exposure uses `FundProfile.sector_weights` when a fundamentals snapshot exists, else catalog tags with an even split.
- Cap room is computed after the purchase. For every capped tag t: `(exposure_t + a·share_t)/(H + a) ≤ cap_t`, so `a ≤ (cap_t·H − exposure_t)/(share_t − cap_t)` when `share_t > cap_t`, otherwise unbounded. The position cap uses the same formula with `share = 1`. Take the minimum, then clamp to `[0, deployable]`.
- `target_w = position_cap × (1.0 Buy | 0.6 Overweight) × risk_factor`, with risk_factor conservative 0.6, balanced 0.8, growth 0.9, aggressive 1.0.
- `resulting_weight_pct = (current_value + amount)/(H + amount)×100`.
- Action `none` also when any holding has `current_price is None`.
- `asset_cap_key`: bonds and bond ETFs → `sector_fund`; money market → `None`.
- Add `cap_outer_*` to `_KEY_MAP`.
- `cap_changes` table:
  - gets `ref_change_id INTEGER` and drops `decided_at`
  - statuses: `applied | pending | approved | rejected | superseded`
  - a new proposal for a key with an open pending row first inserts `superseded` for that row
  - values are clamped to `[0.5×BALANCED[key], outer[key]]`
- Per-label caps (e.g. US 65%) are deferred.

**Task 7 (B12, B15):**
- One module-level AI job slot plus a lock (pattern: `routers/system.py` `_build_active`).
  - `POST /run` → 409 when busy.
  - `GET /api/ai/jobs/current` replaces `/jobs/{id}`.
  - Weekly and monthly jobs use the same slot and skip when it is busy.
- `/run` refuses up front with `{ok:false}` when the estimate exceeds what is left in the tier's share.
- In `SegmentReport`, `deployable` is allocated across Buy rows in descending conviction order; each row is ≤ the money still left.
- `ai_view`/`ai_sizing` are attached by the routers at read time and never stored in snapshots. Define `BlendedView`/`SizingSuggestion` above `Recommendation`.

**Task 9 (B10):**
- `build(repo, macro: MacroService | None = None)`. Tests inject a fake.
- Macro items map from `MacroDataPoint{name, value(str), date, unit, source}` with `as_of = date`.
- Valuations per region: catalog region tags joined with `get_fundamentals(symbols)`.

**Task 11 (B9):**
- `weights_view` returns:
  - `by_asset` from `summary.holdings[].current_value`
  - `by_currency` by trading currency (also displayed on the Portfolio page in Task 12, covering §13 "non-base exposure shown")
  - `by_region`/`by_sector`/`by_asset_type` from allocation percentages
- `rebalancing[].area` = `{"dimension": "region"|"sector"|"asset_type"|"currency", "label": <a label that was sent>}`. Unknown labels are dropped.
- `target_pct` is clamped to the current caps. `total` = holdings value + deployable.
- Weights are rendered with 1 decimal and a `%` sign. The backstop ignores numbers immediately followed by `%`, with a test.
