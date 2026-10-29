# DEVLOG

## Current status

- Branch `feature/ai-tier`: AI tier Phase A built and reviewed (253 tests). Phase B plan written
  (`docs/superpowers/plans/2026-10-30-ai-tier-phase-b-analysis-sizing.md`).
- Next: wave 0 reviews (Phase A code, Phase B plan) → fixes → Phase B execution.

## Bug register

IDs are stable. Prefixes: `A` = Phase A review findings, `B` = Phase B plan findings,
`C` = coordinator (browser pass), `P<n>` = Phase B task agents (pre-assigned per task).

| ID | Status | Summary |
|---|---|---|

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
