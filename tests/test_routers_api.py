"""Integration tests for API routers: watchlist, portfolio, config, data, alerts, profile."""
import re
import json
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.services.profile import ProfileService


@pytest.fixture()
def client(monkeypatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "api_test.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()
    yield TestClient(create_app())
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Profile API
# ---------------------------------------------------------------------------

def test_get_profile_returns_404_when_missing(client: TestClient) -> None:
    response = client.get("/api/profile/default")
    assert response.status_code == 404


def test_save_and_get_profile(client: TestClient) -> None:
    payload = {
        "display_name": "Matteo",
        "age_range": "35-44",
        "country": "Italy",
        "base_currency": "EUR",
        "lump_sum_amount": 10000,
        "monthly_budget": 500,
        "risk_tolerance": "balanced",
        "investment_horizon": "long",
        "objectives": ["wealth_growth"],
        "preferred_regions": ["Europe"],
        "preferred_sectors": ["technology"],
        "preferred_assets": ["etf", "stock"],
        "excluded_sectors": [],
        "notification_preferences": {},
    }
    put_resp = client.put("/api/profile/default", json=payload)
    assert put_resp.status_code == 200

    get_resp = client.get("/api/profile/default")
    assert get_resp.status_code == 200
    assert get_resp.json()["profile"]["display_name"] == "Matteo"


# ---------------------------------------------------------------------------
# Watchlist API
# ---------------------------------------------------------------------------

def test_watchlist_empty_on_fresh_db(client: TestClient) -> None:
    response = client.get("/api/watchlist/")
    assert response.status_code == 200
    assert response.json()["entries"] == []


def test_add_to_watchlist(client: TestClient) -> None:
    payload = {"symbol": "VWCE", "name": "Vanguard FTSE All-World", "asset_id": "VWCE.DE"}
    response = client.post("/api/watchlist/", json=payload)
    assert response.status_code == 201
    assert response.json()["symbol"] == "VWCE"


def test_add_duplicate_returns_409(client: TestClient) -> None:
    payload = {"symbol": "VWCE", "name": "Vanguard FTSE All-World", "asset_id": "VWCE.DE"}
    client.post("/api/watchlist/", json=payload)
    response = client.post("/api/watchlist/", json=payload)
    assert response.status_code == 409


def test_remove_from_watchlist(client: TestClient) -> None:
    client.post("/api/watchlist/", json={"symbol": "VWCE", "name": "Vanguard", "asset_id": "VWCE.DE"})
    response = client.delete("/api/watchlist/VWCE")
    assert response.status_code == 204

    remaining = client.get("/api/watchlist/").json()["entries"]
    assert remaining == []


def test_remove_nonexistent_returns_404(client: TestClient) -> None:
    response = client.delete("/api/watchlist/GHOST")
    assert response.status_code == 404


def test_add_holding_via_watchlist_api(client: TestClient) -> None:
    payload = {
        "symbol": "CSPX",
        "name": "iShares Core S&P 500",
        "asset_id": "CSPX.L",
        "entry_price": 500.0,
        "quantity": 10.0,
        "is_external": True,
        "asset_type": "etf",
        "regions": ["United States"],
        "sectors": ["diversified"],
    }
    response = client.post("/api/watchlist/", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["symbol"] == "CSPX"
    assert data["quantity"] == 10.0


# ---------------------------------------------------------------------------
# Portfolio API
# ---------------------------------------------------------------------------

def test_portfolio_summary_and_allocation_empty_then_with_holding(client: TestClient) -> None:
    """Both /portfolio/summary and /portfolio/allocation reflect holdings state."""
    # Empty state.
    summary = client.get("/api/portfolio/summary").json()
    assert summary["holdings_count"] == 0
    assert summary["total_cost_basis"] == 0.0

    allocation = client.get("/api/portfolio/allocation").json()
    assert allocation["total_market_value"] == 0.0
    assert allocation["by_asset_type"] == []

    # Add a holding and re-check.
    client.post("/api/watchlist/", json={
        "symbol": "CSPX",
        "name": "iShares Core S&P 500",
        "asset_id": "CSPX.L",
        "entry_price": 500.0,
        "quantity": 5.0,
        "is_external": True,
        "asset_type": "etf",
        "regions": ["United States"],
        "sectors": ["diversified"],
    })

    summary = client.get("/api/portfolio/summary").json()
    assert summary["holdings_count"] == 1
    assert summary["total_cost_basis"] == pytest.approx(2500.0)

    allocation = client.get("/api/portfolio/allocation").json()
    assert any(b["label"] == "etf" for b in allocation["by_asset_type"])


def test_portfolio_summary_reports_base_currency(client: TestClient) -> None:
    """Contract the Portfolio page relies on to label totals and warn about excluded holdings."""
    summary = client.get("/api/portfolio/summary").json()
    assert summary["base_currency"] == "EUR"
    assert summary["unconverted_symbols"] == []

    allocation = client.get("/api/portfolio/allocation").json()
    assert allocation["base_currency"] == "EUR"
    assert allocation["unconverted_symbols"] == []


# ---------------------------------------------------------------------------
# Config API
# ---------------------------------------------------------------------------

def test_get_config_returns_all_keys(client: TestClient) -> None:
    response = client.get("/api/config/")
    assert response.status_code == 200
    config = response.json()
    assert "market_provider" in config
    assert "smtp_host" in config


def test_save_config_and_read_back(client: TestClient) -> None:
    client.post("/api/config/", json={"market_provider": "demo"})
    response = client.get("/api/config/")
    assert response.status_code == 200
    assert response.json()["market_provider"] == "demo"


def test_save_config_unknown_keys_ignored(client: TestClient) -> None:
    response = client.post("/api/config/", json={"unknown_key": "value"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    # Unknown key should not appear in the config response.
    config = client.get("/api/config/").json()
    assert "unknown_key" not in config


# ---------------------------------------------------------------------------
# Data export / import API
# ---------------------------------------------------------------------------

def test_export_import_roundtrip(client: TestClient) -> None:
    """Export returns valid JSON with the required envelope; re-importing it succeeds."""
    client.post("/api/watchlist/", json={"symbol": "VWCE", "name": "Vanguard", "asset_id": "VWCE.DE"})

    export_resp = client.get("/api/data/export")
    assert export_resp.status_code == 200
    assert export_resp.headers["content-type"].startswith("application/json")
    data = export_resp.json()
    assert "export_version" in data
    assert "exported_at" in data

    import_resp = client.post(
        "/api/data/import",
        files={"file": ("backup.json", io.BytesIO(export_resp.content), "application/json")},
    )
    assert import_resp.status_code == 200
    assert import_resp.json()["ok"] is True


def test_import_rejects_non_json_file(client: TestClient) -> None:
    response = client.post(
        "/api/data/import",
        files={"file": ("backup.csv", io.BytesIO(b"col1,col2"), "text/csv")},
    )
    assert response.status_code == 400


def test_import_rejects_wrong_version(client: TestClient) -> None:
    payload = json.dumps({"export_version": "99", "exported_at": "2025-01-01T00:00:00"}).encode()
    response = client.post(
        "/api/data/import",
        files={"file": ("backup.json", io.BytesIO(payload), "application/json")},
    )
    assert response.status_code == 400
    assert "Unsupported" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Alerts API
# ---------------------------------------------------------------------------

def test_alerts_history_empty_on_fresh_db(client: TestClient) -> None:
    response = client.get("/api/alerts/history")
    assert response.status_code == 200
    assert response.json()["alerts"] == []


def test_digest_preview_returns_none_before_first_cycle(client: TestClient) -> None:
    response = client.get("/api/alerts/digest-preview")
    assert response.status_code == 200
    # With no profile saved, digest should be None or empty.
    data = response.json()
    assert "digest" in data


# ---------------------------------------------------------------------------
# System / health
# ---------------------------------------------------------------------------

def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Config secret masking
# ---------------------------------------------------------------------------

_SECRET_KEYS = [
    "anthropic_api_key", "smtp_password", "telegram_bot_token", "github_token",
    "alpha_vantage_key", "twelve_data_key",
]


def test_get_config_masks_secrets(client: TestClient) -> None:
    config = client.get("/api/config/").json()
    assert all(config[k] == "" for k in _SECRET_KEYS)

    client.post("/api/config/", json={k: f"real-{k}" for k in _SECRET_KEYS})
    response = client.get("/api/config/")
    config = response.json()
    assert all(config[k] == "__set__" for k in _SECRET_KEYS)
    assert "real-" not in response.text


def test_save_config_ignores_secret_placeholder(client: TestClient) -> None:
    client.post("/api/config/", json={"anthropic_api_key": "sk-real", "smtp_host": "a"})
    client.post("/api/config/", json={"anthropic_api_key": "__set__", "smtp_host": "b"})
    from investapp.services.app_settings import AppSettingsService
    from investapp.storage import AppRepository

    svc = AppSettingsService(AppRepository())
    assert svc.get("anthropic_api_key") == "sk-real"
    assert svc.get("smtp_host") == "b"


# ---------------------------------------------------------------------------
# AI status / test
# ---------------------------------------------------------------------------

def test_ai_status_defaults_and_no_key_material(client: TestClient) -> None:
    status = client.get("/api/ai/status").json()
    assert status["configured"] is False
    assert status["monthly_cap"] == 90.0
    assert status["remaining_tier2"] == 90.0
    assert status["remaining_tier3"] == 0.0
    assert status["spent_this_month"] == 0.0
    assert status["by_job_type"] == {}
    assert status["share_portfolio_weights"] is False

    client.post("/api/config/", json={"anthropic_api_key": "sk-secret-123", "ai_provider": "anthropic"})
    response = client.get("/api/ai/status")
    assert "sk-secret-123" not in response.text
    assert "api_key" not in response.text


def test_ai_test_when_not_configured(client: TestClient) -> None:
    response = client.post("/api/ai/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert "not configured" in body["error"]


def test_ai_test_error_never_leaks_key(client: TestClient, monkeypatch) -> None:
    from investapp.services.ai_client import AiClient

    monkeypatch.setattr(AiClient, "is_configured", lambda self: True)

    def boom(self, req, n):
        raise RuntimeError("401 bad key sk-secret-123")

    monkeypatch.setattr(AiClient, "complete", boom)
    client.post("/api/config/", json={"anthropic_api_key": "sk-secret-123", "ai_provider": "anthropic"})
    body = client.post("/api/ai/test").json()
    assert body["ok"] is False
    assert "sk-secret-123" not in body["error"]


def test_get_config_lists_secret_keys(client: TestClient) -> None:
    """A9: the browser takes its secret-key list from the server, not its own copy."""
    assert sorted(client.get("/api/config/").json()["secret_keys"]) == sorted(_SECRET_KEYS)


def test_settings_page_has_secret_clear_control(client: TestClient) -> None:
    """Each stored secret can be cleared from the form (sends "")."""
    html = client.get("/").text
    assert "secret-clear-btn" in html


# ---------------------------------------------------------------------------
# AI caps
# ---------------------------------------------------------------------------

def _pending_region_change(client: TestClient, value: float = 0.80) -> int:
    from investapp.services.app_settings import AppSettingsService
    from investapp.services.caps import CapProposal, apply_proposals
    from investapp.storage import AppRepository

    repo = AppRepository()
    client.get("/api/ai/caps")  # DB is initialised by app startup
    (row,) = apply_proposals(repo, AppSettingsService(repo),
                             [CapProposal(cap_key="region", value=value, reason="r")], "ai_assessment")
    return row["change_id"]


def test_ai_caps_get_defaults(client: TestClient) -> None:
    body = client.get("/api/ai/caps").json()
    assert body["current"] == {"single_stock": 0.05, "sector_fund": 0.15, "sector": 0.30, "region": 0.75}
    assert body["outer"]["single_stock"] == 0.10
    assert body["pending"] == [] and body["history"] == []


def test_ai_caps_approve_and_reject(client: TestClient) -> None:
    cid = _pending_region_change(client)
    assert [p["change_id"] for p in client.get("/api/ai/caps").json()["pending"]] == [cid]
    assert client.post(f"/api/ai/caps/{cid}/approve").json()["status"] == "approved"
    assert client.get("/api/ai/caps").json()["current"]["region"] == 0.80
    assert client.post(f"/api/ai/caps/{cid}/approve").status_code == 409
    cid2 = _pending_region_change(client, 0.84)
    assert client.post(f"/api/ai/caps/{cid2}/reject").json()["status"] == "rejected"
    assert client.get("/api/ai/caps").json()["current"]["region"] == 0.80
    assert client.post("/api/ai/caps/9999/approve").status_code == 404


def test_ai_caps_outer_put_validates(client: TestClient) -> None:
    ok = client.put("/api/ai/caps/outer", json={"region": 0.8})
    assert ok.status_code == 200 and ok.json()["outer"]["region"] == 0.8
    for bad in ({"region": 0}, {"region": 1.5}, {"region": "x"}, {"region": True}, {"nope": 0.5}, {}):
        assert client.put("/api/ai/caps/outer", json=bad).status_code == 422, bad
    assert client.get("/api/ai/caps").json()["outer"]["region"] == 0.8


# ---------------------------------------------------------------------------
# AI segment analysis and AI views on recommendations
# ---------------------------------------------------------------------------

import threading
import time
from datetime import datetime, timedelta, timezone

from investapp import catalog as _catalog
from investapp.models import (
    AiResult, AllocationSlice, AssetCandidate, FundamentalsSnapshot, PeriodFigures,
    ProfileFitSummary, Recommendation, SuitabilityAssessment,
)
from investapp.routers import ai as ai_router
from investapp.services.analysis import slot
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

_REPLY = json.dumps({"signal": "bullish", "confidence": 80, "reasoning": "Strong margins. Fine."})


class _SegClient:
    """Fake AiClient: never touches the network. `gate` blocks call number `block_at`."""

    def __init__(self, configured=True, cost=0.01, block_at=None):
        self.configured, self.cost, self.block_at = configured, cost, block_at
        self.requests: list = []
        self.reached, self.gate = threading.Event(), threading.Event()

    def is_configured(self):
        return self.configured

    def model_for(self, req):
        return "fake-model"

    def estimate_cost(self, req, input_tokens=None):
        return self.cost

    def complete(self, req, input_tokens_estimate=None):
        self.requests.append(req)
        if self.block_at is not None and len(self.requests) == self.block_at:
            self.reached.set()
            assert self.gate.wait(10)
        return AiResult(text=_REPLY, provider="anthropic", model="fake-model", input_tokens=10,
                        output_tokens=5, cost_usd=0.01, stop_reason="end_turn")


def _stock_cand(symbol: str) -> AssetCandidate:
    return AssetCandidate(
        asset_id=symbol.lower(), symbol=symbol, name=symbol, asset_type="stock",
        regions=["United States"], sectors=["Technology"], risk_level="balanced", notes="",
        latest_price=10.0, price_currency="EUR")


@pytest.fixture()
def seg(client: TestClient, monkeypatch):
    """Two stocks AAA > BBB in the latest ranking, with fundamentals; a fake AI client."""
    client.get("/api/ai/status")
    cands = [_stock_cand("AAA"), _stock_cand("BBB")]
    monkeypatch.setattr(_catalog, "load_catalog", lambda: cands)
    repo = AppRepository()
    summary = ProfileFitSummary(
        investor_style="x",
        suitability_assessment=SuitabilityAssessment(
            risk_capacity_score=50, recommended_risk_tolerance="balanced", liquidity_posture="x"),
        core_allocations=[AllocationSlice(sleeve="core", target_weight=100, rationale="x")],
        satellite_allocations=[], watchlist_themes=[], recommended_channels=[])
    repo.save_recommendation_snapshot(DEFAULT_PROFILE_ID, summary, [
        Recommendation(candidate=c, match_score=90 - i, portfolio_role="core", reasons=[])
        for i, c in enumerate(cands)])
    for i, sym in enumerate(("AAA", "BBB")):
        repo.upsert_fundamentals(FundamentalsSnapshot(
            symbol=sym, fetched_at="2026-10-01T00:00:00", kind="stock", sector="Tech",
            metrics={"roe": 0.3}, content_hash=sym,
            annual=[PeriodFigures(period_end="2025-12-31", revenue=100.0 + i, net_income=20.0)]))
    fake = _SegClient()
    monkeypatch.setattr(ai_router, "_make_client", lambda settings, budget: fake)
    monkeypatch.setattr(slot, "_last", None)
    yield fake, repo
    slot.release_ai_slot()


def _wait_finished(client: TestClient) -> dict:
    for _ in range(100):
        body = client.get("/api/ai/jobs/current").json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_segment_estimate_counts_uncached_calls_and_makes_none(client, seg) -> None:
    fake, _ = seg
    fake.cost = 0.5
    body = client.post("/api/ai/segments/estimate", json={}).json()
    assert body["symbols"] == ["AAA", "BBB"] and body["uncached_calls"] == 6
    assert body["estimated_cost_usd"] == pytest.approx(3.0) and body["remaining_usd"] == 90.0
    assert fake.requests == []


def test_segment_run_reports_rows_by_conviction(client, seg) -> None:
    fake, repo = seg
    repo.save_profile(ProfileService().default_profile().model_copy(update={"lump_sum_amount": 1000}))
    assert client.post("/api/ai/segments/run", json={}).json()["ok"] is True
    body = _wait_finished(client)
    assert body["status"] == "done" and body["done"] == body["total"] == 2
    assert body["report"]["analysed"] == 2
    rows = body["result"]["rows"]
    assert {r["symbol"] for r in rows} == {"AAA", "BBB"}
    convictions = [r["conviction"] for r in rows]
    assert convictions == sorted(convictions, reverse=True)
    assert rows[0]["rating"] == "Buy" and rows[0]["key_risk"] == "Strong margins."
    assert body["result"]["consider_buying"]


def test_second_concurrent_run_is_refused(client, seg) -> None:
    fake, _ = seg
    fake.block_at = 1
    assert client.post("/api/ai/segments/run", json={}).json()["ok"] is True
    assert fake.reached.wait(5)
    assert client.post("/api/ai/segments/run", json={}).status_code == 409
    fake.gate.set()
    assert _wait_finished(client)["status"] == "done"


def test_jobs_current_progress_moves_while_a_slow_client_runs(client, seg) -> None:
    fake, _ = seg
    fake.block_at = 4  # first call of the second symbol
    client.post("/api/ai/segments/run", json={})
    assert fake.reached.wait(5)
    mid = client.get("/api/ai/jobs/current").json()
    assert (mid["status"], mid["done"], mid["total"]) == ("running", 1, 2)
    fake.gate.set()
    end = _wait_finished(client)
    assert (end["status"], end["done"]) == ("done", 2)


def test_run_refused_up_front_when_estimate_exceeds_remaining(client, seg) -> None:
    fake, _ = seg
    fake.cost = 40.0  # 6 uncached calls = 240 > 90 left in tier 2
    body = client.post("/api/ai/segments/run", json={}).json()
    assert body["ok"] is False and body["remaining_usd"] == 90.0
    assert fake.requests == [] and slot.current_job() is None
    assert client.get("/api/ai/jobs/current").json()["status"] == "idle"


def test_run_when_not_configured_ends_not_configured(client, seg) -> None:
    fake, _ = seg
    fake.configured = False
    client.post("/api/ai/segments/run", json={})
    body = _wait_finished(client)
    assert body["status"] == "not_configured" and body["result"] is None
    assert fake.requests == []


_PREVIEW_PROFILE = {
    "display_name": "T", "age_range": "35-44", "country": "Italy", "base_currency": "EUR",
    "lump_sum_amount": 10000, "monthly_budget": 500, "risk_tolerance": "balanced",
    "investment_horizon": "long", "objectives": ["wealth_growth"], "preferred_regions": [],
    "preferred_sectors": [], "preferred_assets": ["etf", "stock"], "excluded_sectors": [],
    "notification_preferences": {},
}


def _blend_row(symbol: str, age_days: int) -> dict:
    when = datetime.now(timezone.utc) - timedelta(days=age_days)
    return {"symbol": symbol, "source": "blend", "rating": "Buy", "conviction": 0.7,
            "horizon_days": 252, "thesis": "x", "benchmark": "SWDA.L",
            "created_at": when.isoformat(timespec="seconds")}


def test_preview_attaches_ai_view_only_when_younger_than_30_days(client) -> None:
    def cards():
        resp = client.post("/api/recommendations/preview", json=_PREVIEW_PROFILE)
        assert resp.status_code == 200
        return resp.json()["recommendations"]

    first = cards()
    assert first and all(r["ai_view"] is None for r in first)
    symbol = first[0]["candidate"]["symbol"]
    repo = AppRepository()

    repo.insert_ai_decision(_blend_row(symbol, age_days=40))
    assert next(r for r in cards() if r["candidate"]["symbol"] == symbol)["ai_view"] is None

    repo.insert_ai_decision(_blend_row(symbol, age_days=2))
    card = next(r for r in cards() if r["candidate"]["symbol"] == symbol)
    assert card["ai_view"]["rating"] == "Buy" and card["ai_sizing"] is not None


def test_markets_page_has_segment_analysis_button(client: TestClient) -> None:
    html = client.get("/").text
    assert 'id="segment-analyse-btn"' in html
    assert 'id="segment-report"' in html
    assert 'id="cfg-ai-pinned-list"' in html


# ---------------------------------------------------------------------------
# Portfolio assessment API
# ---------------------------------------------------------------------------

from investapp.services import portfolio_assessment as _assessment
from investapp.services.app_settings import AppSettingsService

_ASSESS_REPLY = json.dumps({
    "diagnosis": "Fine.", "scores": {k: 4 for k in _assessment.SCORE_KEYS},
    "proposed_caps": [{"cap_key": "single_stock", "value": 0.04, "reason": "tighter"}],
    "rebalancing": []})


class _AssessClient(_SegClient):
    def complete(self, req, input_tokens_estimate=None):
        super().complete(req, input_tokens_estimate)  # records and optionally blocks
        return AiResult(text=_ASSESS_REPLY, provider="anthropic", model="fake-model",
                        input_tokens=10, output_tokens=5, cost_usd=0.02, stop_reason="end_turn")


@pytest.fixture()
def assess(client: TestClient, monkeypatch):
    client.get("/api/ai/status")
    AppSettingsService(AppRepository()).save(
        {"ai_provider": "anthropic", "ai_share_portfolio_weights": "1"})
    monkeypatch.setattr(_catalog, "load_catalog", lambda: [])
    fake = _AssessClient()
    monkeypatch.setattr(ai_router, "_make_client", lambda settings, budget: fake)
    monkeypatch.setattr(slot, "_last", None)
    yield fake
    slot.release_ai_slot()


def test_assessment_refused_before_spend_when_sharing_off(client, assess) -> None:
    AppSettingsService(AppRepository()).save({"ai_share_portfolio_weights": "0"})
    msg = "Portfolio assessment needs 'Share portfolio weights' turned on in Settings, or a local model."
    est = client.post("/api/ai/assessment/estimate").json()
    assert est["ok"] is False and est["detail"] == msg
    assert client.post("/api/ai/assessment/run").json() == {"ok": False, "detail": msg}
    assert assess.requests == [] and slot.current_job() is None


def test_assessment_run_refused_when_estimate_exceeds_remaining(client, assess) -> None:
    assess.cost = 500.0
    body = client.post("/api/ai/assessment/run").json()
    assert body["ok"] is False and body["remaining_usd"] == 90.0
    assert assess.requests == [] and slot.current_job() is None


def test_assessment_progress_visible_via_jobs_current(client, assess) -> None:
    assert client.get("/api/ai/assessment/latest").json() == {"assessment": None}
    assess.block_at = 1
    assert client.post("/api/ai/assessment/run").json() == {"ok": True, "total": 1}
    assert assess.reached.wait(5)
    mid = client.get("/api/ai/jobs/current").json()
    assert (mid["status"], mid["kind"], mid["done"], mid["total"]) == ("running", "assessment", 0, 1)
    assert client.post("/api/ai/assessment/run").status_code == 409
    assess.gate.set()
    end = _wait_finished(client)
    assert (end["status"], end["kind"], end["done"]) == ("done", "assessment", 1)
    assert end["result"]["scores"]["risk_fit"] == 4
    latest = client.get("/api/ai/assessment/latest").json()["assessment"]
    assert latest["assessment_id"] == end["result"]["assessment_id"]
    assert latest["cap_changes"][0]["status"] == "applied"


def test_portfolio_page_has_assessment_card_and_caps_panel(client: TestClient) -> None:
    html = client.get("/").text
    assert 'id="assessment-card"' in html
    assert 'id="caps-panel"' in html


# ---------------------------------------------------------------------------
# Review fixes (C1, C2, C3, R9)
# ---------------------------------------------------------------------------

def test_card_buttons_have_complete_click_handlers(client: TestClient, seg) -> None:
    """Quotes in the arguments must not end the onclick attribute early."""
    from html.parser import HTMLParser
    handlers = []

    class Buttons(HTMLParser):
        def handle_starttag(self, tag, attrs):
            handlers.append(dict(attrs).get("onclick") or "")

    html = client.get("/").text
    Buttons().feed(html)
    for name in ("quickAddToWatchlist(", "openPortfolioModal("):
        found = [h for h in handlers if name in h]
        assert found and all('"AAA", "AAA"' in h or '"BBB", "BBB"' in h for h in found)
        assert all(h.rstrip().endswith(")") for h in found)
    assert "const arg = v => _esc(JSON.stringify(v));" in html
    assert "loadCatalogPrices(${JSON" not in html


def test_c2_server_rendered_cards_show_a_fresh_ai_view(client: TestClient, seg) -> None:
    # seg stored a ranking snapshot (AAA > BBB): the page builds its board from it.
    badge = re.compile(r'ai-view-badge"[^>]*>.*?</svg>Buy <', re.S)
    assert not badge.search(client.get("/").text)
    AppRepository().insert_ai_decision(_blend_row("AAA", age_days=2))
    assert badge.search(client.get("/").text)


def test_c3_segment_estimate_says_when_ai_is_not_configured(client, seg) -> None:
    fake, _ = seg
    fake.configured = False
    body = client.post("/api/ai/segments/estimate", json={}).json()
    assert body["configured"] is False and "not configured" in body["detail"]
    assert fake.requests == []


def test_c3_segment_ui_stops_at_the_estimate_when_not_configured(client: TestClient) -> None:
    html = client.get("/").text
    assert "j.configured === false" in html


def test_r9_jobs_current_shows_the_last_weekly_outcome(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(slot, "_last", None)
    assert client.get("/api/ai/jobs/current").json()["status"] == "idle"
    slot.set_last({"status": "done", "kind": "weekly_ai_analysis", "done": 3, "total": 3,
                   "report": None, "result": None})
    body = client.get("/api/ai/jobs/current").json()
    assert (body["kind"], body["status"], body["done"]) == ("weekly_ai_analysis", "done", 3)


def test_c1_price_coverage_kpi_is_a_count_not_a_percent(client: TestClient) -> None:
    html = client.get("/").text
    assert "price_data_coverage || 0}%" not in html
    assert "price_data_coverage || 0}/" in html


def test_c3_assessment_estimate_says_when_ai_is_not_configured(client: TestClient) -> None:
    body = client.post("/api/ai/assessment/estimate").json()
    assert body["ok"] is False and "not configured" in body["detail"]
    # The UI shows that detail and returns before it builds the Run confirm.
    html = client.get("/").text
    est = html[html.index("async function assessmentEstimate"):html.index("async function assessmentRun")]
    assert est.index("if (!j.ok)") < est.index("conf.innerHTML")


# ---------------------------------------------------------------------------
# The profile form, and answers that must not pass a failure off as "nothing"
# ---------------------------------------------------------------------------

_FORM = dict(
    display_name="Alex", age_range="35-44", country="Italy", base_currency="EUR", lump_sum_amount="1000",
    monthly_budget="100", risk_tolerance="balanced", investment_horizon="long", objectives=["wealth_growth"],
    preferred_regions=["Europe"], preferred_sectors=["technology"], preferred_assets=["etf"],
    emergency_fund_months="6", max_drawdown_comfort="20")


def test_a_currency_in_words_is_stored_as_its_code(client: TestClient) -> None:
    client.post("/dashboard/profile", data={**_FORM, "base_currency": " euro ", "excluded_sectors": "tobacco; energy, weapons"})
    saved = client.get("/api/profile/default").json()["profile"]
    assert saved["base_currency"] == "EUR" and saved["excluded_sectors"] == ["tobacco", "energy", "weapons"]


def test_a_refused_profile_says_so_and_keeps_the_old_one(client: TestClient) -> None:
    client.post("/dashboard/profile", data=_FORM)
    for wrong in ({"emergency_fund_months": "400"}, {"risk_tolerance": "reckless"}, {"max_ter_pct": "low"}):
        page = client.post("/dashboard/profile", data={**_FORM, "display_name": "Changed", **wrong})
        assert page.status_code == 200 and "Your profile was not saved. Check" in page.text
    assert client.get("/api/profile/default").json()["profile"]["display_name"] == "Alex"


def test_a_hidden_tab_opens_when_a_field_in_it_is_wrong(client: TestClient) -> None:
    script = client.get("/").text
    assert "addEventListener('invalid'" in script and '<select name="base_currency"' in script


def test_news_that_did_not_answer_is_not_no_news(monkeypatch) -> None:
    import httpx

    from investapp.services import news
    answers = [httpx.Response(429)]
    real = httpx.Client
    monkeypatch.setattr(news.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(lambda r: answers[-1])))
    service = news.NewsService()
    assert service.fetch_market_news() == [] and service.unavailable()
    answers.append(httpx.Response(200, text="<rss><channel><item><title>Up</title></item></channel></rss>"))
    now = news.time.time()
    monkeypatch.setattr(news.time, "time", lambda: now + 6 * 60)  # a failure is kept for minutes, not hours
    assert [i.title for i in service.fetch_market_news()] == ["Up"] and not service.unavailable()


@pytest.mark.parametrize("hours_ago, kept", [([75, 74, 73, 51, 50], [51, 50]), ([26, 20, 3, 2], [20, 3, 2])])
def test_one_day_chart_shows_the_last_session(monkeypatch, hours_ago, kept) -> None:
    """Closed since yesterday or longer: the last session, not an empty chart."""
    import time

    import httpx

    from investapp.services import providers
    now = int(time.time())
    stamps = [now - h * 3600 for h in hours_ago]
    body = {"chart": {"result": [{"meta": {"currency": "EUR"}, "timestamp": stamps,
                                  "indicators": {"quote": [{"close": [float(h) for h in hours_ago]}]}}]}}
    real = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **k: real(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))))
    points = providers.YahooQuoteProvider().fetch_intraday_prices("ENEL.MI", "1d")
    assert [p["price"] for p in points] == [float(h) for h in kept]
