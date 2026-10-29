# DEVLOG

## Current status

- Branch `feature/ai-tier`: AI tier Phases A and B built (448 tests after the wave-end fix
  round). Wave-end review "ready after fixes"; all findings fixed and re-reviewed.
- Next: re-review the fix round, then the user decides merge/push. Phase C (TradingAgents deep
  dive, scorecard) gets its own plan.

## Bug register

IDs are stable. Prefixes: `A` = Phase A review findings, `B` = Phase B plan findings,
`C` = coordinator (browser pass), `P<n>` = Phase B task agents, `R` = wave-end review.
A/B findings are recorded as rulings in the plan's Amendments section.

| ID | Status | Summary |
|---|---|---|
| P7-1 | fixed (be6a8bb) | Persona cache key ignored the symbol; identical filings shared a cache entry |
| C1 | fixed (d76a9c0..69bfb63) | Portfolio "Price coverage" KPI shows a count with a % sign |
| C2 | fixed (d76a9c0..69bfb63) | Server-rendered cards never get AI views (ui.py skips attach_ai_views) |
| C3 | fixed (d76a9c0..69bfb63) | Segment estimate offers "~$0.00" when AI is not configured; error only after Run |
| C4 | open (likely pre-existing) | At 360 px Markets (filter bar) and Portfolio scroll horizontally |
| R1 | fixed (d76a9c0..69bfb63) | Segment report never suggests buys for assets not held (catalog has no prices) |
| R2 | fixed (d76a9c0..69bfb63) | Blend/look-through dedupe on any historical key: stale views, A→B→A wrong |
| R3 | fixed (d76a9c0..69bfb63) | Assessment targets and amounts use different bases (holdings vs holdings + deployable) |
| R4 | fixed (d76a9c0..69bfb63) | Estimate raises 500 on an unpriced model name |
| R5 | fixed (d76a9c0..69bfb63) | Raw counts in the market context can trip the privacy backstop |
| R6–R8 | fixed (d76a9c0..69bfb63) | Dead B8 loop; listed duplications; privacy set rebuilt on every call |
| R9 | fixed (d76a9c0..69bfb63) | Weekly/monthly jobs don't set the shared job outcome or progress |
| R10 | fixed (coordinator) | DEVLOG out of date; CLAUDE.md fixes are in the fix round |

## Log

### 2026-10-30
- Phase A merged into `feature/ai-tier` (commits 0b77d00..ae2eb95); final review clean.
- Phase B plan committed (8234733).
- Wave 0 started: review Phase A implementation; review Phase B plan.
- Wave 0 done: 14 Phase A findings (A1–A14), 17 plan findings (B1–B17). Rulings written into the
  plan's "Amendments" section (a0e02eb). Key: persona cache keyed on filings (B1); sizing ignores
  "diversified"/"Global" tags and computes cap room after the purchase (B2/B3); privacy via
  fail-closed allow-lists (B7, user asked for field-based); AI errors abstain without log rows (B4).
- Wave 1 started: Phase A fixes (A2–A10, A13, A14, minor units, Dockerfile, secret clear).
- Wave 1 done (e5e9eff..ce5ba42), tests 253 → 274:
  - A2: a reply that fails to parse now settles the estimated usage.
  - A3: an unpriced served model keeps its name and is priced at the worst-case rate.
  - A6: the input-token estimate is optional.
  - A9: settings gained get_bool/get_float and one secret-key list, and secrets got a Clear button.
  - A5: an empty fundProfile counts as a fund.
  - A14: a fresh database gets one fundamentals refresh at start-up.
  - A13: quant signals look up symbols in their original case.
  - A4: ZAc/ILA minor units are normalised, and the cost-basis label says "at today's rate".
  - Docker installs the AI extra.
  - Open: the Clear button's behaviour has no test (served-page check only).
- Wave 2 started: Phase B Task 1 (privacy allow-lists) ∥ Task 2 (decision log, analyst interface).
- Wave 2 done (b266009, daf9f88).
  - Prompts are built from fail-closed allow-lists in `ai_payload` (`profile_view`, `snapshot_view`, `weights_view`).
  - The backstop matches small numbers only near a held symbol or unit word.
  - `ai_decisions` log added; benchmarks are CSPX.L, EXSA.DE, EIMI.L and SWDA.L.
- Security review fix (70dea67): the privacy guard compares magnitudes, so a negative P&L is caught. It keeps raw pence values and watchlist quantities.
- Wave 3 done (tests 386):
  - Task 3 personas (filings-keyed cache) and Task 4 look-through + blend (cache_keyed rows, no duplicate inserts).
  - Task 9 market context, and Task 6 caps + sizing (c1b2b09).
  - Ruling: the sizing total P = holdings + deployable cash, because a purchase converts cash and leaves P unchanged. The holdings-only formula blocked every first stock buy. Cost if wrong: weights are shown relative to a portfolio that includes uninvested budget.
  - Ruling: asset-class and style tags (fixed-income and its sub-classes, money-market, dividend, factors, esg) are not sectors. Such ETFs are broad unless they carry a real sector tag. Cost if wrong: a style ETF could exceed 15% unchecked.
  - Open: personas call the private `AiClient._model_for`; add a public `model_for` in Task 7.
- Wave 4 started: Task 5 (runner, segments, weekly job) ∥ Task 10 (cap proposals and approval).
- Wave 4 done (tests 403):
  - Task 10: tightening applies, loosening pends; superseded rows; floor clamp.
  - Task 5: runner, shortlists, weekly job on the shared job slot `analysis/slot.py`.
- Wave 5 done (be6a8bb, bd3785d; tests 415): Task 7 segment API (estimate/run/jobs/current, up-front budget refusal, deployable money split by conviction), AI views attached at read time; P7-1.
- Wave 6 done (tests 430): Task 8 segment UI; Task 11 portfolio assessment + monthly job. Cherry-pick conflict in tests/test_routers_api.py (both sides appended); resolved by keeping both.
- Wave 7 done (tests 431): Task 12 assessment card, caps panel, currency exposure, docs.
- Wave end:
  - Browser pass on a seeded copy of the DB (C1–C4).
  - Opus review: R1–R10, "ready after fixes".
  - One fix round dispatched (R1–R9, C1–C3).
- Wave-end fix round done (d76a9c0..69bfb63, tests 448); scoped re-review: all addressed.
