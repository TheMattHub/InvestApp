"""Persona analysts with a fake client: no network, no keys."""
import json
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import AiResult, FundamentalsSnapshot, PeriodFigures
from investapp.services.ai_budget import BudgetExceeded
from investapp.services.ai_client import AiNotConfigured, AiRefusal
from investapp.services.ai_privacy import PrivacyViolation
from investapp.services.analysis.base import AnalysisContext
from investapp.services.analysis.personas import (
    DEEP_VALUE, GARP, QUALITY, cache_key, snapshot_filings_hash, snapshot_prompt,
)
from investapp.storage import AppRepository, init_db

GOOD = json.dumps({"signal": "bullish", "confidence": 80, "reasoning": "Strong margins."})


class FakeClient:
    def __init__(self, reply=GOOD, error=None):
        self.reply, self.error, self.requests = reply, error, []

    def model_for(self, req):
        return "fake-model"

    def complete(self, req, input_tokens_estimate=None):
        self.requests.append(req)
        if self.error:
            raise self.error
        return AiResult(text=self.reply, provider="anthropic", model="fake-model",
                        input_tokens=10, output_tokens=5, cost_usd=0.01, stop_reason="end_turn")


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "p.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _snap(**kw) -> FundamentalsSnapshot:
    base = dict(
        symbol="AAPL", fetched_at="2026-10-01T00:00:00", kind="stock", sector="Tech",
        metrics={"roe": 0.3, "pe_trailing": 25.0, "market_cap": 1e12},
        annual=[PeriodFigures(period_end="2025-12-31", revenue=100.0, net_income=20.0)],
        content_hash="h1")
    base.update(kw)
    return FundamentalsSnapshot(**base)


def _ctx(repo, client):
    return AnalysisContext(repo=repo, client=client, as_of="2026-10-29")


def _row(repo):
    return repo.latest_decisions(["AAPL"]).get("AAPL")


def test_bullish_writes_one_row(repo):
    client = FakeClient()
    view = QUALITY.analyse("AAPL", _snap(), _ctx(repo, client))
    assert view.conviction == pytest.approx(0.8) and not view.abstained
    row = _row(repo)
    assert row["source"] == "quality_compounder" and row["conviction"] == pytest.approx(0.8)
    assert row["benchmark"] == "SWDA.L"
    req = client.requests[0]
    assert (req.tier, req.job_type, req.max_output_tokens, req.effort) == (
        2, "persona:quality_compounder", 1600, "low")


def test_bearish_and_neutral_mapping(repo):
    bear = json.dumps({"signal": "bearish", "confidence": 40, "reasoning": "x"})
    neutral = json.dumps({"signal": "neutral", "confidence": 90, "reasoning": "x"})
    assert DEEP_VALUE.analyse("AAPL", _snap(), _ctx(repo, FakeClient(bear))).conviction == pytest.approx(-0.4)
    assert GARP.analyse("AAPL", _snap(), _ctx(repo, FakeClient(neutral))).conviction == 0.0


def test_cache_hit_no_call_no_row(repo):
    QUALITY.analyse("AAPL", _snap(), _ctx(repo, FakeClient()))
    client = FakeClient()
    view = QUALITY.analyse("AAPL", _snap(), _ctx(repo, client))
    assert client.requests == [] and view.cost_usd == 0 and view.conviction == pytest.approx(0.8)
    assert view.thesis == "Strong margins."
    assert repo.latest_decision_by_cache_key(view.cache_key)["decision_id"] == _row(repo)["decision_id"]


def test_price_only_change_hits_cache_filing_change_misses(repo):
    QUALITY.analyse("AAPL", _snap(), _ctx(repo, FakeClient()))
    price_moved = _snap(metrics={"roe": 0.3, "pe_trailing": 40.0, "market_cap": 2e12},
                        content_hash="h2")
    client = FakeClient()
    QUALITY.analyse("AAPL", price_moved, _ctx(repo, client))
    assert client.requests == []
    QUALITY.analyse("AAPL", _snap(metrics={"roe": 0.35, "pe_trailing": 25.0}), _ctx(repo, client))
    assert len(client.requests) == 1


def test_key_depends_on_analyst_and_model():
    s = _snap()
    assert cache_key(QUALITY, "m", "A", s) != cache_key(GARP, "m", "A", s)
    assert cache_key(QUALITY, "m", "A", s) != cache_key(QUALITY, "m2", "A", s)
    assert snapshot_filings_hash(s) == snapshot_filings_hash(_snap(content_hash="other"))


@pytest.mark.parametrize("reply", ["garbage", "{}", '{"signal":"maybe","confidence":5}',
                                   '{"signal":"bullish","confidence":"high"}'])
def test_unparseable_abstains_without_row(repo, reply):
    view = QUALITY.analyse("AAPL", _snap(), _ctx(repo, FakeClient(reply)))
    assert view.abstained and view.data_gaps == ["unparseable_reply"]
    assert _row(repo) is None


def test_fenced_json_and_confidence_clamped(repo):
    reply = '```json\n{"signal":"bullish","confidence":250,"reasoning":"r"}\n```'
    assert QUALITY.analyse("AAPL", _snap(), _ctx(repo, FakeClient(reply))).conviction == 1.0


def test_fund_abstains_without_call(repo):
    client = FakeClient()
    view = QUALITY.analyse("VWCE.DE", _snap(kind="fund", symbol="VWCE.DE"), _ctx(repo, client))
    assert view.abstained and view.data_gaps == ["not_a_stock"] and client.requests == []


@pytest.mark.parametrize("error,gap", [
    (AiRefusal("no"), "ai_refused"), (PrivacyViolation("p"), "privacy_block"),
    (RuntimeError("boom"), "ai_error")])
def test_errors_abstain_without_row(repo, error, gap):
    view = QUALITY.analyse("AAPL", _snap(), _ctx(repo, FakeClient(error=error)))
    assert view.abstained and view.data_gaps == [gap]
    assert _row(repo) is None


@pytest.mark.parametrize("error", [BudgetExceeded("b"), AiNotConfigured("n")])
def test_budget_and_not_configured_reraised(repo, error):
    with pytest.raises(type(error)):
        QUALITY.analyse("AAPL", _snap(), _ctx(repo, FakeClient(error=error)))


def test_no_client_raises_not_configured(repo):
    with pytest.raises(AiNotConfigured):
        QUALITY.analyse("AAPL", _snap(), _ctx(repo, None))


def test_prompt_has_no_volatile_fields(repo):
    client = FakeClient()
    QUALITY.analyse("AAPL", _snap(), _ctx(repo, client))
    prompt = client.requests[0].prompt
    assert prompt == snapshot_prompt(_snap())
    for banned in ("fetched_at", "content_hash", "data_gaps"):
        assert banned not in prompt


def test_prompts_name_no_person():
    for p in (QUALITY, DEEP_VALUE, GARP):
        for name in ("Buffett", "Graham", "Lynch", "Munger"):
            assert name not in p.system
    assert (QUALITY.horizon_days, DEEP_VALUE.horizon_days, GARP.horizon_days) == (252, 252, 126)


def test_identical_filings_of_two_symbols_do_not_share_a_cache_entry(repo):
    client = FakeClient()
    QUALITY.analyse("AAA", _snap(symbol="AAA"), _ctx(repo, client))
    view = QUALITY.analyse("BBB", _snap(symbol="BBB"), _ctx(repo, client))
    assert len(client.requests) == 2 and view.cost_usd > 0
    assert repo.latest_decisions(["BBB"], source="quality_compounder")["BBB"]["symbol"] == "BBB"
