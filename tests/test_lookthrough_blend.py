"""ETF look-through analyst and conviction blend."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import (
    AnalystView, AssetCandidate, FundamentalsSnapshot, FundProfile, QuantSignalSet,
)
from investapp.services.analysis import lookthrough as lt
from investapp.services.analysis.base import AnalysisContext
from investapp.services.analysis.blend import blend, record_blend
from investapp.storage import AppRepository, get_connection, init_db

AS_OF = "2026-10-30"
PRICE_INFO = {"price": 100.0, "currency": "EUR", "benchmark": "SWDA.L", "benchmark_price": 90.0}


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "lt.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _cand(symbol, asset_type="stock", ter=None):
    return AssetCandidate(asset_id=symbol.lower(), symbol=symbol, name=symbol,
                          asset_type=asset_type, regions=["Europe"], sectors=[],
                          risk_level="balanced", notes="", ter_pct=ter)


@pytest.fixture()
def cat(monkeypatch):
    entries = [_cand("ETF1.L", "etf", ter=0.6), _cand("ASML.AS"), _cand("SAP.DE"), _cand("NESN.SW")]
    monkeypatch.setattr(lt.catalog, "load_catalog", lambda: entries)
    return entries


def _view(c, horizon=252, abstained=False, gaps=None, analyst="a"):
    return AnalystView(analyst=analyst, symbol="X", as_of=AS_OF, conviction=c,
                       abstained=abstained, horizon_days=horizon, data_gaps=gaps or [])


def _fund(holdings, **kw):
    return FundamentalsSnapshot(symbol="ETF1.L", fetched_at="x", kind="fund",
                                fund=FundProfile(top_holdings=holdings, **kw))


def _ctx(repo):
    return AnalysisContext(repo=repo, client=None, as_of=AS_OF)


def _blend_row(repo, symbol, conviction):
    repo.insert_ai_decision({"symbol": symbol, "source": "blend", "rating": "Buy",
                             "conviction": conviction, "horizon_days": 252,
                             "benchmark": "SWDA.L", "cache_key": f"{symbol}-{conviction}"})


# ---- blend -----------------------------------------------------------------

def test_blend_mean_ignores_abstain():
    b = blend("X", [_view(0.8), _view(None, abstained=True), _view(0.4)], AS_OF)
    assert b.conviction == pytest.approx(0.6) and b.rating == "Buy"


def test_blend_all_abstain_has_no_rating():
    b = blend("X", [_view(None, abstained=True, gaps=["g"])], AS_OF)
    assert b.rating is None and b.conviction is None and b.horizon_days is None
    assert b.data_gaps == ["g"]


@pytest.mark.parametrize("c,rating", [
    (0.5, "Buy"), (0.4999, "Overweight"), (0.15, "Overweight"), (0.1499, "Hold"),
    (0.0, "Hold"), (-0.1499, "Hold"), (-0.15, "Underweight"), (-0.4999, "Underweight"),
    (-0.5, "Sell"), (-1.0, "Sell"),
])
def test_threshold_edges(c, rating):
    assert blend("X", [_view(c)], AS_OF).rating == rating


def test_blend_median_horizon_and_sorted_gaps():
    b = blend("X", [_view(0.2, 126, gaps=["b"]), _view(0.2, 252, gaps=["a"]),
                    _view(0.2, 252, gaps=["a", "c"])], AS_OF)
    assert b.horizon_days == 252 and b.data_gaps == ["a", "b", "c"]


def test_record_blend_skips_duplicate(repo):
    b = blend("X", [_view(0.6)], AS_OF)
    first = record_blend(repo, b, PRICE_INFO)
    assert isinstance(first, int)
    assert record_blend(repo, b, PRICE_INFO) is None
    row = repo.latest_decisions(["X"], source="blend")["X"]
    assert row["decision_id"] == first and row["rating"] == "Buy"
    assert row["cache_key"] and row["benchmark_price"] == 90.0
    # A changed input is a new decision.
    assert record_blend(repo, blend("X", [_view(0.1)], AS_OF), PRICE_INFO) is not None


def test_record_blend_all_abstain_writes_nothing(repo):
    assert record_blend(repo, blend("X", [_view(None, abstained=True)], AS_OF), PRICE_INFO) is None


# ---- look-through ----------------------------------------------------------

def test_lookthrough_coverage_40_with_ter_penalty(repo, cat):
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 0.4},
                  {"symbol": "ZZZ", "name": "", "weight": 0.6}])  # ZZZ not in the catalog
    v = lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    assert not v.abstained and v.conviction == pytest.approx(0.3)  # 0.5 - 0.2 (TER 0.6%)
    row = repo.latest_decisions(["ETF1.L"], source="etf_lookthrough")["ETF1.L"]
    assert row["cost_usd"] == 0 and row["cache_key"] == v.cache_key


def test_lookthrough_coverage_20_abstains_without_row(repo, cat):
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 0.2},
                  {"symbol": "ZZZ", "name": "", "weight": 0.8}])
    v = lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    assert v.abstained and v.data_gaps == ["low_holdings_coverage"]
    assert repo.latest_decisions(["ETF1.L"]) == {}


def test_coverage_denominator_is_listed_holdings_not_one(repo, cat):
    # Weights sum to 0.5 (top-10 listing): 0.2 covered of 0.5 listed = 40% -> not abstaining.
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 0.2},
                  {"symbol": "ZZZ", "name": "", "weight": 0.3}])
    assert not lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).abstained


def test_coverage_exactly_30_percent_is_enough(repo, cat):
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 0.3},
                  {"symbol": "ZZZ", "name": "", "weight": 0.7}])
    assert not lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).abstained


def test_yahoo_symbol_matches_catalog_suffix(repo, cat):
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 1.0}])
    assert lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).conviction == pytest.approx(0.3)


def test_exact_symbol_beats_base_match(repo, cat):
    _blend_row(repo, "SAP.DE", -0.4)
    snap = _fund([{"symbol": "SAP.DE", "name": "", "weight": 1.0}])
    v = lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    assert v.conviction == pytest.approx(-0.6)


def test_quant_fallback_when_no_blend(repo, cat, monkeypatch):
    monkeypatch.setattr(lt, "compute_quant_signals",
                        lambda syms, r: {"SAP.DE": QuantSignalSet(symbol="SAP.DE", composite=0.7)})
    snap = _fund([{"symbol": "SAP", "name": "", "weight": 1.0}])
    assert lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).conviction == pytest.approx(0.5)


def test_ter_unit_fallback_and_size_penalty(repo, monkeypatch):
    # No catalog TER: expense_ratio 0.0075 (fraction) = 0.75% > 0.50% -> -0.2; 50M assets -> -0.1.
    monkeypatch.setattr(lt.catalog, "load_catalog",
                        lambda: [_cand("ETF1.L", "etf"), _cand("ASML.AS")])
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 1.0}],
                 expense_ratio=0.0075, total_assets=50e6)
    assert lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).conviction == pytest.approx(0.2)
    # 0.2% fraction is 0.2%, below the limit: no penalty (guards against a x100 mix-up).
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 1.0}], expense_ratio=0.002)
    assert lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).conviction == pytest.approx(0.5)


def test_conviction_clamped(repo, cat):
    _blend_row(repo, "ASML.AS", -0.95)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 1.0}])
    assert lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo)).conviction == -1.0


def test_routes_by_snapshot_kind(repo, cat):
    stock = FundamentalsSnapshot(symbol="ASML.AS", fetched_at="x", kind="stock")
    v = lt.LookThroughAnalyst().analyse("ASML.AS", stock, _ctx(repo))
    assert v.abstained and v.data_gaps == ["not_a_fund"]
    # No snapshot: the catalog type decides; an ETF without holdings data abstains differently.
    assert lt.LookThroughAnalyst().analyse("ETF1.L", None, _ctx(repo)).data_gaps == ["no_holdings_data"]
    assert lt.LookThroughAnalyst().analyse("ASML.AS", None, _ctx(repo)).data_gaps == ["not_a_fund"]


def test_rerun_does_not_duplicate_row(repo, cat):
    _blend_row(repo, "ASML.AS", 0.5)
    snap = _fund([{"symbol": "ASML", "name": "", "weight": 1.0}])
    a = lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    b = lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    assert a.cache_key == b.cache_key
    with get_connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM ai_decisions WHERE source='etf_lookthrough'").fetchone()["n"]
    assert n == 1


# ---- R2: a re-run compares against the symbol's latest row for that source ----------------

def _age_rows(repo, days):
    from datetime import datetime, timedelta, timezone
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with get_connection() as conn:
        conn.execute("UPDATE ai_decisions SET created_at = ?", (when,))


def test_r2_a_b_a_leaves_a_latest(repo):
    a, b = blend("X", [_view(0.6)], AS_OF), blend("X", [_view(0.1)], AS_OF)
    assert record_blend(repo, a, PRICE_INFO) is not None
    assert record_blend(repo, b, PRICE_INFO) is not None
    assert record_blend(repo, a, PRICE_INFO) is not None
    assert repo.latest_decisions(["X"], source="blend")["X"]["rating"] == "Buy"


def test_r2_same_key_8_days_later_is_a_new_row(repo):
    a = blend("X", [_view(0.6)], AS_OF)
    first = record_blend(repo, a, PRICE_INFO)
    _age_rows(repo, 8)
    second = record_blend(repo, a, PRICE_INFO)
    assert second is not None and second != first


def test_r2_same_key_2_days_later_is_no_new_row(repo):
    a = blend("X", [_view(0.6)], AS_OF)
    record_blend(repo, a, PRICE_INFO)
    _age_rows(repo, 2)
    assert record_blend(repo, a, PRICE_INFO) is None


def test_r2_lookthrough_rewrites_a_stale_row(repo, cat):
    _blend_row(repo, "ASML.AS", 0.8)
    snap = _fund([{"symbol": "ASML", "weight": 0.5}])
    lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    _age_rows(repo, 8)
    lt.LookThroughAnalyst().analyse("ETF1.L", snap, _ctx(repo))
    with get_connection() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM ai_decisions WHERE source = 'etf_lookthrough'").fetchone()["n"]
    assert n == 2


# ---- D2: optional AI-written thesis -----------------------------------------

class _FakeClient:
    def __init__(self, text="AI thesis.", exc=None):
        self.text, self.exc, self.reqs, self.stop_reason = text, exc, [], "end_turn"

    def complete(self, req, input_tokens_estimate=0):
        self.reqs.append(req)
        if self.exc:
            raise self.exc
        from investapp.models import AiResult
        return AiResult(text=self.text, provider="x", model="m", input_tokens=1,
                        output_tokens=1, cost_usd=0.0, stop_reason=self.stop_reason)


def _thesis_setup(repo):
    _blend_row(repo, "ASML.AS", 0.5)
    return _fund([{"symbol": "ASML", "name": "ASML Holding", "weight": 0.4},
                  {"symbol": "ZZZ", "name": "", "weight": 0.6}])


def _run(repo, client):
    ctx = AnalysisContext(repo=repo, client=client, as_of=AS_OF)
    return lt.LookThroughAnalyst().analyse("ETF1.L", _thesis_setup(repo), ctx)


def test_ai_thesis_used_conviction_unchanged(repo, cat):
    client = _FakeClient("Concentrated in semiconductor equipment.")
    v = _run(repo, client)
    assert v.thesis == "Concentrated in semiconductor equipment."
    assert v.conviction == pytest.approx(0.3)
    row = repo.latest_decisions(["ETF1.L"], source="etf_lookthrough")["ETF1.L"]
    assert row["thesis"] == v.thesis
    req = client.reqs[0]
    assert (req.tier, req.job_type, req.max_output_tokens, req.effort) == (2, "etf_thesis", 1400, "low")


@pytest.mark.parametrize("exc", ["budget", "notconf", "error", "refusal"])
def test_template_kept_on_failure(repo, cat, exc):
    from investapp.services.ai_budget import BudgetExceeded
    from investapp.services.ai_client import AiNotConfigured, AiRefusal
    err = {"budget": BudgetExceeded("cap"), "notconf": AiNotConfigured("x"),
           "error": RuntimeError("boom"), "refusal": AiRefusal("no")}[exc]
    v = _run(repo, _FakeClient(exc=err))
    assert v.thesis.startswith("Holdings coverage") and not v.abstained
    assert v.conviction == pytest.approx(0.3)
    assert repo.latest_decisions(["ETF1.L"], source="etf_lookthrough")["ETF1.L"]["thesis"] == v.thesis


def test_template_kept_when_the_reply_was_cut_off(repo, cat):
    client = _FakeClient("Concentrated in semi")
    client.stop_reason = "max_tokens"
    assert _run(repo, client).thesis.startswith("Holdings coverage")


def test_template_without_client(repo, cat):
    assert _run(repo, None).thesis.startswith("Holdings coverage")


def test_no_call_when_setting_off(repo, cat):
    repo.save_settings({"ai_etf_thesis": "0"})
    client = _FakeClient()
    assert _run(repo, client).thesis.startswith("Holdings coverage")
    assert client.reqs == []


def test_no_call_when_cache_key_matches_latest_row(repo, cat):
    first = _FakeClient()
    _run(repo, first)
    second = _FakeClient("Other text.")
    _run(repo, second)
    assert len(first.reqs) == 1 and second.reqs == []


def test_same_key_8_days_later_reuses_thesis_without_a_call(repo, cat):
    _run(repo, _FakeClient("Concentrated in semiconductor equipment."))
    _age_rows(repo, 8)
    second = _FakeClient("Other text.")
    v = _run(repo, second)
    assert second.reqs == [] and v.thesis == "Concentrated in semiconductor equipment."
    with get_connection() as conn:
        rows = conn.execute("SELECT thesis FROM ai_decisions WHERE source = 'etf_lookthrough' "
                            "ORDER BY decision_id").fetchall()
    assert [r["thesis"] for r in rows] == ["Concentrated in semiconductor equipment."] * 2


def test_prompt_has_weights_in_percent_and_no_amounts(repo, cat):
    client = _FakeClient()
    _run(repo, client)
    prompt = client.reqs[0].prompt
    assert '"weight_pct":40.0' in prompt and "ASML Holding" in prompt
    assert "quantity" not in prompt and "shares" not in prompt and "value" not in prompt
