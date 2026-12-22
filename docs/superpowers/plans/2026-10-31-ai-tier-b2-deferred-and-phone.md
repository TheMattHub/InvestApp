# AI Tier — B2 (Deferred Items and Phone UX) Plan

> Executed with coordinating-agent-waves. Progress lives in `docs/DEVLOG.md`.

**Goal:**
- Ship the four items Phase B deferred:
  - D1: Batch API for the weekly analysis
  - D2: AI-written ETF thesis
  - D3: per-label caps
  - D4: cost basis at the purchase-date exchange rate
- Make every page usable at phone width (U1 audit, U2 fixes).

**Spec:** `docs/superpowers/specs/2026-10-29-ai-analysis-tier-design.md` (§6.3, §9, §13, §13a). Phase B plan + Amendments: `docs/superpowers/plans/2026-10-30-ai-tier-phase-b-analysis-sizing.md`.

## Global Constraints

- All Phase A/B constraints still hold:
  - core runs without the AI extra
  - no network in tests
  - every AI call is budget- and privacy-checked
  - allow-list payloads
  - append-only logs
- Never sum amounts in different currencies. A missing rate means the item is excluded and listed, never guessed.
- Phone: no horizontal page scroll at 360, 390 and 430 px (`document.documentElement.scrollWidth <= innerWidth`, measured in a real browser). Touch targets are ≥ 40 px. Numbers use tabular digits. No layout shift when live values update.
- Commit per item; do not push.

## D1 — Batch API for the weekly analysis

- Spec §9: "overnight batch API (half price)" for scheduled persona runs. Only the weekly job uses the batch; on-demand segment runs stay synchronous.
- `AiClient.submit_batch(reqs: list[AiRequest]) -> str`:
  - Anthropic provider only. For the local provider, the runner falls back to synchronous calls.
  - Runs the privacy check per request before submitting.
  - Reserves the summed estimate at batch prices (`batch=True` in `cost_usd`) under one reservation.
  - Uses `client.messages.batches.create` (Python SDK; read `python/claude-api/batches.md` in the claude-api skill).
- `AiClient.collect_batch(batch_id) -> list[tuple[custom_id, AiResult | Exception]] | None`:
  - Returns None while the batch is still processing.
  - Settles real usage with `batch=True` and releases the unused part of the reservation.
  - Results are keyed by `custom_id`, never by position.
- Table `ai_batches (batch_id TEXT PRIMARY KEY, created_at, status, kind, payload_json, reservation_id, cost_usd, completed_at)`. `payload_json` maps `custom_id` → (symbol, analyst, cache_key).
  - Reservations are in-process. On restart, an open batch's reservation is re-created from its estimate, so the money stays counted.
- The weekly job:
  1. Build every uncached persona request.
  2. Submit one batch.
  3. Return.
- A new job `collect_ai_batches` runs every 15 minutes:
  - It collects finished batches and writes decision rows exactly as synchronous personas do (same parsing, same abstain rules).
  - It then runs look-through and blends for the affected symbols.
  - It expires batches older than 26 hours as `expired` and releases their reservation.
- Tests: a fake batch client covering:
  - submitting reserves the half-price estimate
  - collecting while processing returns None
  - collecting when done writes rows and settles
  - an errored item abstains
  - expiry releases the reservation
  - a restart re-creates the reservation
  - the local provider falls back to synchronous calls

## D2 — AI-written ETF thesis (optional)

- After the math conviction, one AI call writes the thesis from public data only:
  - top holdings (names, weights)
  - TER and size
  - coverage
  - the math conviction
- The conviction stays the math value; the AI writes text only.
- Setting `ai_etf_thesis` (bool), default `1`.
- Cached on the look-through cache_key, so a re-run with the same inputs makes no call.
- On any AI error or when AI is not configured, keep the template thesis.
- `max_output_tokens=300`, effort low.

## D3 — Per-label caps

- Cap keys may be `region:<label>` or `sector:<label>`. The label must be one used in the catalog tags (checked against the catalog).
- Each label cap is bounded by the generic outer bound for its dimension and floored at 0.5 × the generic balanced value.
- `current_caps` returns the generic keys plus active overrides. `sizing.suggest` uses the override for that tag when present, else the generic cap.
- The portfolio assessment may propose label caps. Same rules apply: tightening applies, loosening pends, supersede.
- The caps panel lists overrides under their dimension. The user can remove one, which inserts a `user` row restoring the generic cap.
- Tests:
  - an override binds sizing for that tag only
  - an unknown label is rejected
  - the bounds hold
  - the assessment proposal flows through apply/decide
  - removing an override restores the generic cap

## D4 — Cost basis at the purchase-date exchange rate

- `holding_metadata` gains `entry_fx_rate REAL` and `entry_fx_date TEXT` (additive migration via `_MIGRATION_STATEMENTS`).
- When a holding is saved with a purchase date and a currency other than the base:
  - Fetch the close of the `<CUR><BASE>=X` pair on that date (Yahoo chart, nearest earlier trading day).
  - Store it.
  - With no purchase date, store today's rate and today's date.
- Backfill job: once at start-up, then daily. It fills missing entry rates for existing holdings, in batches, with the cooldown on failure.
- Portfolio:
  - cost basis = entry price × qty × entry rate
  - current value = price × qty × current rate
  - P&L therefore includes the currency gain or loss
  - holdings with no entry rate fall back to today's rate and are listed as `cost_at_today_fx`
  - the KPI label shows "at purchase-date rate" or "partly at today's rate (N holdings)"
- Tests:
  - a USD holding bought at 1.10 and now at 1.00 shows the currency loss
  - a missing entry rate falls back and is listed
  - the migration on an existing DB keeps rows
  - the backfill fills the rate

## U1 — Phone audit (read-only)

- Drive every page (Dashboard, Markets, Portfolio, Watchlist, Settings, System, and each modal: chart, add-to-portfolio, segment report) at 360, 390 and 430 px, and at 1920 px, in Playwright.
- For each page record:
  - scrollWidth vs innerWidth
  - elements wider than the viewport
  - touch targets < 40 px
  - text < 12 px
  - tables that overflow
  - fixed/sticky elements covering content
  - the sidebar's behaviour
  - layout shift on polling (segment/assessment progress)
- Output: a ranked issue list with selectors, plus screenshots (in `.playwright-mcp/`, deleted after use).

## U2 — Phone fixes (after the user picks a navigation pattern)

- Before styling, present 2–3 rendered mock-ups of the phone navigation (bottom tab bar / top bar + drawer / collapsed icon rail) and let the user pick.
- Then apply the pick and fix the U1 issues:
  - a responsive sidebar
  - stacked cards
  - tables as stacked rows or horizontal scroll inside their own container (never the page)
  - a filter bar that wraps or folds
  - modals that are full-screen on phones
  - ≥ 40 px touch targets
  - tabular digits on KPIs
- Tests: a Playwright check (marked `integration` or `ui`, not in the fast set) that asserts no horizontal scroll at 360/390/430 on each page. Plus served-page tests for the viewport meta and breakpoints.

### Overhaul gate (user, 2026-10-29)

- A full UI/UX overhaul may come later. If U1 shows that phone fixes need very large changes (rewriting most of `index.html`, a new layout system), stop and propose the overhaul as its own plan instead of patching.
- U2 fixes stay compatible with that: CSS tokens and breakpoints, no new framework.

## U3 — Use the app from the phone without a computer on (user, 2026-10-29)

- Today the app runs on the desktop/laptop; the phone can only reach it while that machine is on. The user wants the phone to be enough.
- That needs an always-on host plus private, authenticated access. Options to present (with cost and effort) before building:
  - a small always-on box at home (mini PC / Raspberry Pi) running the existing Docker image, reached through a private network such as Tailscale (no public port)
  - a small cloud VM or container host with the same image, behind HTTPS and a login
- Whatever the host: login required (the roadmap's "authentication" item moves earlier), HTTPS, secrets in env not in the DB dump, the database backed up, scheduled jobs keep running there.
- Phone side: a web-app manifest and icon so the page installs to the home screen (PWA); no native app.
- Decision needed from the user (host option) after U2; U3 has its own [plan](2026-12-22-u3-phone-only-use.md).

## Waves

1. D1 ∥ D2 (worktrees) ∥ U1 (read-only).
2. D3 ∥ D4 (D4 waits for D1's storage changes to merge).
3. Mock-ups → user pick → U2 (owns index.html, including the D3/D4 UI bits).
4. Wave end: full suite, a browser pass at 360/390/430/1920, opus review "simpler, not cleverer", one fix round.
