"""Analysis runner, segment shortlists and the weekly job: fake client, no network."""
import json
from pathlib import Path

import pytest

from investapp import catalog
from investapp.config import get_settings
from investapp.models import (
    AiResult, AllocationSlice, AssetCandidate, FundamentalsSnapshot, FundProfile,
    PeriodFigures, ProfileFitSummary, Recommendation, Segment, SuitabilityAssessment,
)
from investapp.services.ai_budget import BudgetExceeded
from investapp.services.analysis import runner, slot
from investapp.services.analysis.segments import pinned_segments, shortlist
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, init_db

# conftest replaces runner.run_weekly_job with a no-op for every test; keep the real one.
REAL_WEEKLY_JOB = runner.run_weekly_job

GOOD = json.dumps({"signal": "bullish", "confidence": 80, "reasoning": "Strong margins."})


class FakeClient:
    def __init__(self, configured=True, max_calls=None):
        self.configured, self.max_calls, self.requests = configured, max_calls, []

    def is_configured(self):
        return self.configured

    def supports_batch(self):  # synchronous path; batches are covered in test_ai_batches.py
        return False

    def model_for(self, req):
        return "fake-model"

    def complete(self, req, input_tokens_estimate=None):
        if self.max_calls is not None and len(self.requests) >= self.max_calls:
            raise BudgetExceeded("monthly cap reached")
        self.requests.append(req)
        return AiResult(text=GOOD, provider="anthropic", model="fake-model",
                        input_tokens=10, output_tokens=5, cost_usd=0.01, stop_reason="end_turn")


def _cand(symbol, asset_type="stock", regions=("United States",), sectors=("Technology",),
          categories=()):
    return AssetCandidate(
        asset_id=symbol.lower(), symbol=symbol, name=symbol, asset_type=asset_type,
        regions=list(regions), sectors=list(sectors), risk_level="balanced", notes="",
        asset_categories=list(categories))


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "r.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


@pytest.fixture()
def cat(monkeypatch):
    entries = [_cand("AAA"), _cand("BBB"), _cand("ASML.AS", regions=("Europe",)),
               _cand("ETF1.L", "etf", regions=("Europe",), sectors=())]
    monkeypatch.setattr(catalog, "load_catalog", lambda: entries)
    return entries


@pytest.fixture(autouse=True)
def _free_slot():
    yield
    slot.release_ai_slot()


def _stock(symbol, revenue=100.0):
    return FundamentalsSnapshot(
        symbol=symbol, fetched_at="2026-10-01T00:00:00", kind="stock", sector="Tech",
        metrics={"roe": 0.3},
        annual=[PeriodFigures(period_end="2025-12-31", revenue=revenue, net_income=20.0)],
        content_hash=f"{symbol}{revenue}")


def _save_ranking(repo, candidates):
    summary = ProfileFitSummary(
        investor_style="x",
        suitability_assessment=SuitabilityAssessment(
            risk_capacity_score=50, recommended_risk_tolerance="balanced", liquidity_posture="x"),
        core_allocations=[AllocationSlice(sleeve="core", target_weight=100, rationale="x")],
        satellite_allocations=[], watchlist_themes=[], recommended_channels=[])
    repo.save_recommendation_snapshot(DEFAULT_PROFILE_ID, summary, [
        Recommendation(candidate=c, match_score=90 - i, portfolio_role="core", reasons=[])
        for i, c in enumerate(candidates)])


def _hold(repo, symbol):
    entry = repo.add_to_watchlist(DEFAULT_PROFILE_ID, symbol, symbol)
    repo.save_holding_metadata(entry.entry_id, 10.0)


def _blend_symbols(repo, symbols):
    return set(repo.latest_decisions(symbols, source="blend"))


# ---- runner ----------------------------------------------------------------

def test_budget_exhausted_keeps_finished_blends(repo, cat):
    repo.upsert_fundamentals(_stock("AAA"))
    repo.upsert_fundamentals(_stock("BBB", revenue=250.0))  # other filings: no cache hit
    client = FakeClient(max_calls=4)  # AAA: 3 calls, BBB: 1 call, then the cap
    blends, rep = runner.analyse_symbols(repo, client, ["AAA", "BBB"])
    assert rep.status == "stopped_budget" and rep.symbols == 2 and rep.analysed == 1
    assert set(blends) == {"AAA"}
    assert _blend_symbols(repo, ["AAA", "BBB"]) == {"AAA"}
    assert rep.cost_usd == pytest.approx(0.04)  # BBB's one finished call was paid for


def test_not_configured_makes_no_calls(repo, cat):
    repo.upsert_fundamentals(_stock("AAA"))
    client = FakeClient(configured=False)
    blends, rep = runner.analyse_symbols(repo, client, ["AAA"])
    assert rep.status == "not_configured" and not client.requests and blends == {}


def test_no_fundamentals_abstains_without_a_call(repo, cat):
    client = FakeClient()
    blends, rep = runner.analyse_symbols(repo, client, ["AAA"])
    assert rep.status == "done" and rep.abstained == 1 and rep.analysed == 0
    assert "no_fundamentals" in blends["AAA"].data_gaps and not client.requests


def test_second_run_is_all_cache_hits(repo, cat):
    repo.upsert_fundamentals(_stock("AAA"))
    runner.analyse_symbols(repo, FakeClient(), ["AAA"])
    client = FakeClient()
    _, rep = runner.analyse_symbols(repo, client, ["AAA"])
    assert not client.requests and rep.cache_hits == 3 and rep.cost_usd == 0


def test_etfs_are_analysed_after_stocks(repo, cat, monkeypatch):
    repo.upsert_fundamentals(_stock("ASML.AS"))
    client = FakeClient()
    seen = []
    real = runner._LOOKTHROUGH.analyse

    def spy(symbol, snapshot, ctx):
        seen.append((symbol, len(client.requests)))
        return real(symbol, snapshot, ctx)

    monkeypatch.setattr(runner._LOOKTHROUGH, "analyse", spy)
    runner.analyse_symbols(repo, client, ["ETF1.L", "ASML.AS"])  # ETF listed first
    assert seen == [("ETF1.L", 3)]  # the stock's three persona calls came first


def test_lookthrough_reads_fresh_stock_blends_written_in_the_same_run(repo, cat):
    repo.upsert_fundamentals(_stock("ASML.AS"))
    repo.upsert_fundamentals(FundamentalsSnapshot(
        symbol="ETF1.L", fetched_at="x", kind="fund",
        fund=FundProfile(top_holdings=[{"symbol": "ASML", "name": "ASML", "weight": 1.0}])))
    blends, _ = runner.analyse_symbols(repo, FakeClient(), ["ETF1.L", "ASML.AS"])
    # No blend existed before the run and there are no prices for a quant fallback, so the
    # 0.8 conviction can only come from the blend written a moment earlier.
    assert blends["ASML.AS"].conviction == pytest.approx(0.8)
    assert blends["ETF1.L"].conviction == pytest.approx(0.8)


def test_progress_callback(repo, cat):
    calls = []
    runner.analyse_symbols(repo, FakeClient(), ["AAA", "BBB"], lambda d, t: calls.append((d, t)))
    assert calls == [(1, 2), (2, 2)]


# ---- segments --------------------------------------------------------------

def test_pinned_segments_parsed_and_invalid_json_is_empty(repo):
    repo.save_settings({"ai_pinned_segments": json.dumps(
        [{"sector": "Technology"}, {"region": "Europe", "asset_type": "etf"}, {}, "junk"])})
    assert pinned_segments(repo) == [
        Segment(sector="Technology"), Segment(region="Europe", asset_type="etf")]
    for bad in ("not json", "{}", "null"):
        repo.save_settings({"ai_pinned_segments": bad})
        assert pinned_segments(repo) == []


def test_shortlist_includes_held_symbol_outside_top_n(repo, cat):
    ranked = [_cand(f"T{i}") for i in range(5)] + [_cand("HELD"), _cand("X", sectors=("Energy",))]
    _save_ranking(repo, ranked)
    _hold(repo, "HELD")
    got = shortlist(repo, Segment(sector="Technology"), 3)
    assert got == ["T0", "T1", "T2", "HELD"]


def test_shortlist_adds_unranked_holding_and_matches_asset_category(repo, monkeypatch):
    held = _cand("HLD", "etf", categories=("bond",), sectors=())
    monkeypatch.setattr(catalog, "load_catalog", lambda: [held])
    _save_ranking(repo, [_cand("T0")])
    _hold(repo, "HLD")
    assert shortlist(repo, Segment(asset_type="bond"), 5) == ["HLD"]


def test_weekly_symbols_cover_holdings_watchlist_and_pinned(repo, cat):
    _save_ranking(repo, [_cand("T0"), _cand("T1")])
    _hold(repo, "HELD")
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "WATCH", "WATCH")
    repo.save_settings({"ai_pinned_segments": json.dumps([{"sector": "Technology"}])})
    repo.save_settings({"ai_segment_shortlist_size": "1"})
    assert runner.weekly_symbols(repo) == ["HELD", "WATCH", "T0"]


# ---- weekly job and slot ---------------------------------------------------

def test_slot_busy_weekly_job_skips(repo, cat):
    repo.upsert_fundamentals(_stock("AAA"))
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "AAA", "AAA")
    client = FakeClient()
    assert slot.try_acquire_ai_slot("other")
    assert slot.current_job()["kind"] == "other"
    assert REAL_WEEKLY_JOB(repo, client) is None and not client.requests
    slot.release_ai_slot()
    rep = REAL_WEEKLY_JOB(repo, client)
    assert rep is not None and rep.status == "done" and rep.analysed == 1
    assert slot.current_job() is None  # released after the run


def test_weekly_job_skips_when_not_configured(repo, cat):
    assert REAL_WEEKLY_JOB(repo, FakeClient(configured=False)) is None
    assert slot.current_job() is None


def test_weekly_job_registered_for_sunday_0830():
    from investapp.app import _build_scheduler
    from investapp.services.runtime import MonitoringWorkflow
    job = _build_scheduler(MonitoringWorkflow()).get_job("weekly_ai_analysis")
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["day_of_week"], fields["hour"], fields["minute"]) == ("sun", "8", "30")
    assert job.max_instances == 1 and job.coalesce


# ---- segment report: money allocation and estimate -------------------------------------

def _row(symbol, conviction, amount, rating="Buy"):
    from investapp.models import SegmentRow, SizingSuggestion
    return SegmentRow(
        symbol=symbol, rating=rating, conviction=conviction,
        sizing=SizingSuggestion(symbol=symbol, action="buy", amount=amount, currency="EUR",
                                limiting_cap="region", resulting_weight_pct=1.0))


def test_deployable_is_shared_across_buy_rows_in_conviction_order():
    from investapp.services.analysis.segment_report import allocate_deployable
    rows = [_row("A", 0.9, 600.0), _row("B", 0.7, 600.0), _row("C", 0.6, 600.0),
            _row("D", 0.5, 100.0, rating="Overweight")]
    allocate_deployable(rows, 1000.0, 5000.0, {"B": 200.0})
    amounts = [r.sizing.amount for r in rows]
    assert amounts == [600.0, 400.0, None, None]
    assert [r.sizing.action for r in rows] == ["buy", "buy", "hold", "hold"]
    assert sum(a or 0 for a in amounts) <= 1000.0
    assert rows[1].sizing.resulting_weight_pct == pytest.approx(12.0)  # (200+400)/5000
    assert rows[1].sizing.limiting_cap is None and "shared" in rows[1].sizing.notes[-1]
    assert rows[0].sizing.limiting_cap == "region"  # untouched row keeps its own note


def test_deployable_fractional_pot_never_overspent():
    from investapp.services.analysis.segment_report import allocate_deployable
    rows = [_row("A", 0.9, 700.0), _row("B", 0.8, 700.0)]
    allocate_deployable(rows, 1000.5, 5000.0, {})
    assert sum(r.sizing.amount or 0 for r in rows) <= 1000.5


def test_estimate_counts_uncached_persona_calls_and_makes_none(repo, cat):
    from investapp.services.analysis.segment_report import estimate
    repo.upsert_fundamentals(_stock("AAA"))
    client = FakeClient()
    client.estimate_cost = lambda req, n=None: 0.25
    assert estimate(repo, client, ["AAA", "ETF1.L", "ZZZ"]) == (3, pytest.approx(0.75))
    runner.analyse_symbols(repo, FakeClient(), ["AAA"])
    assert estimate(repo, client, ["AAA"]) == (0, 0.0)
    assert not client.requests


def test_progress_setter_updates_the_running_job():
    assert slot.try_acquire_ai_slot("x")
    slot.set_progress(2, 5)
    job = slot.current_job()
    assert (job["done"], job["total"]) == (2, 5)
    slot.release_ai_slot()
    slot.set_progress(1, 1)  # no job: ignored
    assert slot.current_job() is None


# ---- review fixes ------------------------------------------------------------------------

def _save_profile(repo, lump_sum=10000.0):
    from investapp.models import InvestmentHorizon, RiskTolerance, UserProfile
    repo.save_profile(UserProfile(
        display_name="T", age_range="35-44", base_currency="EUR",
        risk_tolerance=RiskTolerance.balanced, investment_horizon=InvestmentHorizon.long,
        lump_sum_amount=lump_sum, monthly_budget=0.0))


def test_r1_segment_report_sizes_unheld_assets_from_stored_prices(repo, cat):
    """R1: load_catalog() carries no latest_price; the report reads it from price snapshots."""
    from investapp.models import BlendedView, Segment
    from investapp.services.analysis.segment_report import build_report
    assert all(c.latest_price is None for c in cat)  # nothing stubbed
    _save_profile(repo)
    repo.save_price_snapshot("AAA", 10.0, "EUR", None, "test")
    view = BlendedView(symbol="AAA", as_of="2026-10-30", rating="Buy", conviction=0.7,
                       horizon_days=252)
    report = build_report(repo, Segment(), {"AAA": view}, 0.0)
    sizing = report.rows[0].sizing
    assert sizing is not None and sizing.action == "buy" and sizing.amount > 0


def test_r9_weekly_job_reports_progress_and_leaves_last_outcome(repo, cat, monkeypatch):
    repo.upsert_fundamentals(_stock("AAA"))
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "AAA", "AAA")
    seen = []
    real = slot.set_progress
    monkeypatch.setattr(slot, "set_progress", lambda d, t: (seen.append((d, t)), real(d, t)))
    slot.set_last(None)
    rep = REAL_WEEKLY_JOB(repo, FakeClient())
    assert rep.status == "done" and seen and seen[-1] == (1, 1)
    last = slot.last()
    assert (last["kind"], last["status"], last["done"], last["total"]) == (
        "weekly_ai_analysis", "done", 1, 1)
    assert last["report"]["analysed"] == 1
