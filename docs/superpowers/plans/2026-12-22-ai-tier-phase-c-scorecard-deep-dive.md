# AI Tier — Phase C (Scorecard and Deep Dive) Implementation Plan

> **For agentic workers:** implement task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show whether past AI views were right (increment 6), and add an on-demand deep dive for one asset (increment 5).

**Spec:** `docs/superpowers/specs/2026-10-29-ai-analysis-tier-design.md` (§7, §8, §9, §12, §14). Source review: [`docs/roadmap.md`](../../roadmap.md#source-review-22-december-2026).

**Status (22 December 2026):** the scorecard is built in [pull request 1](https://github.com/TheMattHub/InvestApp/pull/1) and merged. The deep dive is built as option A below ([pull request 5](https://github.com/TheMattHub/InvestApp/pull/5)).

## Global constraints

- Phase A and B constraints still hold: the core runs without the AI extra, no network in tests, every AI call goes through `AiClient`, prompts come from the allow-lists in `ai_payload.py`.
- Every AI view is logged to `ai_decisions`, so the scorecard can grade it.

---

## Part 1 — Scorecard (increment 6): done

Pull request 1 holds the design and its rulings. In short: a nightly job grades each view once at its horizon, on dividend- and split-adjusted prices, in the benchmark's currency, and the System page shows hit rate and excess return per source.

Possible follow-ups, from the source review. None blocks the merge:

- [x] **Live check:** settlement was run once on live Yahoo data on 22 December 2026, with four made-up views from May. Three were graded (a US, a European and an Indian stock) and the benchmark itself was closed as not scorable, as designed.
- [ ] **Early results:** also grade at 21 and 63 trading days, labelled *early* and kept apart from final results. Without them the first result comes about six months after the first `garp` view, and the others after a year.
- [ ] **Entry price:** start from the first close *after* the decision. The pull request uses the close on the decision day or the last one before it, so a Sunday view starts from Friday's price. TradingAgents made this correction in 0.7.0.
- [ ] **Repeated views:** blends are logged weekly, so one unchanged opinion can count many times. Count only views on the same asset whose periods do not overlap.
- [ ] **Few views:** show "too few to judge" in place of a hit rate below a minimum. 20 independent views is a reasonable start, not a statistical guarantee.

---

## Part 2 — Deep dive (increment 5)

### Why the October design no longer works as written

The design pinned TradingAgents v0.7.x as a Python dependency. On 24 November 2026 the project released 1.0.0, rewritten as a TypeScript terminal program. The last Python release found is 0.7.1 (27 October 2026).

| Option | For | Against |
|---|---|---|
| **A. Small debate inside InvestApp (recommended)** | Uses `AiClient`, so budget cap, privacy check and local models apply unchanged. No new dependency | Fewer data tools than TradingAgents. We maintain the prompts |
| B. Pin Python 0.7.1 | The pipeline the design was written for, including the HTML report | No newer Python release found. Brings LangChain, LangGraph and pandas 3. It makes its own AI calls, outside `AiClient` |
| C. Call the 1.0 program (`tradingagents -p --json`) | Maintained; answers cite sources | Separate binary. Needs a Tauric key for filings, statements and news. Free text, not InvestApp's 5-step rating. Limits are in tokens and time, not dollars. EU and UCITS coverage and price not found |
| D. Drop it | Nothing to build | No depth beyond the segment report |

The tasks below cover option A, the working choice. The owner approved merging it on 22 December 2026. Options B and C would need their own tasks.

### Task 1: Debate service

**Files:** create `src/investapp/services/analysis/deep_dive.py`; modify `storage.py`, `models.py`, `ai_payload.py`; test `tests/test_deep_dive.py`.

- Three calls in order: a **bull** case, a **bear** case that answers it, and a **judge** that decides. Bull and bear use the default model. The judge uses the default model, or the thorough one when the user picks "thorough".
- Inputs, all public: the fundamentals snapshot with its data gaps, return and drawdown figures from stored prices, recent headlines, macro context. Headlines are untrusted text: pass them as quoted data, with no tools available to the model.
- Held assets follow §8: at most "currently held", plus weights when the user opted in.
- Judge reply (JSON): `rating` (5 steps), `conviction`, `horizon_days`, `thesis`, `bull_points`, `bear_points`, `key_risks`, `would_change_my_mind`. An unreadable reply is an abstention.
- Not carried over from the design: price target, entry and stop-loss. InvestApp has no valuation model to support them.
- Store the run in `ai_deep_dives` and log a decision with source `deep_dive`, so the scorecard grades it like the rest.
- Reserve the cost of all three calls before the first one. If a later call fails, keep the finished parts, mark the run incomplete, and log no decision.

Expected cost at $2/$10 (Sonnet) and $4/$20 (Opus) per million tokens, assuming about 26,000 input and 7,000 output tokens in total: about $0.12, or $0.18 with an Opus judge. Measure it on the first real runs.

- [ ] **Step 1:** Write failing tests for: call order; the estimate covers all calls; a refusal or budget stop mid-run; a personal amount never reaches the prompt; an instruction inside a headline is passed only as quoted data; an incomplete run logs no decision.
- [ ] **Step 2:** Implement, run the focused tests, commit: `feat(ai): bull, bear and judge deep dive`.

### Task 2: Run it from an asset card

**Files:** modify `routers/ai.py`, `templates/index.html`; test `tests/test_routers_api.py`, `tests/test_ui_wiring.py`.

- `POST /api/ai/deep-dive/estimate|run` and `GET /api/ai/deep-dive/{symbol}/latest`. Runs use the shared job slot with kind `deep_dive`; 409 when busy.
- "Deep dive" button on asset cards → estimate and budget left → confirm → progress → report with the decision first, then both cases, data gaps, date and cost.
- For ETFs, warn that company figures will be missing.
- When the weekly run turns negative on a held asset, suggest a deep dive. Never start one.
- [ ] **Step 1:** Write failing tests, implement, check at 360 px and 1920 px.
- [ ] **Step 2:** Update the docs, run `ruff check src/` and `pytest tests/ -q`, commit: `feat(ui): deep dive on asset cards`.

## Out of scope

- Backtests of AI views. The models may have seen the outcome in training; only views logged live are graded.
- Grading cap proposals.
- Any order or broker connection (tier 3).
