"""Per-label cap overrides (B2 item D3): region:<label> / sector:<label> keys."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import (
    AllocationBreakdown, AssetCandidate, BlendedView, EnrichedHolding, PortfolioSummary,
    RebalancingArea, RebalancingIdea, UserProfile,
)
from investapp.services.app_settings import AppSettingsService
from investapp.services.caps import (
    BALANCED, CapProposal, apply_proposals, canonical_label_key, current_caps, decide,
    remove_override,
)
from investapp.services.portfolio_assessment import _clamp_to_caps
from investapp.services.sizing import suggest
from investapp.storage import AppRepository, init_db


def _candidate(symbol, regions, sectors):
    return AssetCandidate(
        asset_id=symbol.lower(), symbol=symbol, name=symbol, asset_type="stock", regions=regions,
        sectors=sectors, risk_level="balanced", themes=[], notes="", latest_price=100.0,
        price_currency="EUR", asset_categories=["stock"])


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "label_caps.db"))
    get_settings.cache_clear()
    init_db()
    r = AppRepository()
    r.bulk_upsert_catalog([
        (_candidate("SIE.DE", ["Europe"], ["industrials"]), "curated", []),
        (_candidate("AAPL", ["United States"], ["technology"]), "curated", []),
        (_candidate("CLN", ["Asia"], ["clean-energy"]), "curated", []),
        (_candidate("DIV", ["Global"], ["diversified"]), "curated", []),
    ])
    yield r
    get_settings.cache_clear()


def _propose(repo, key, value, source="ai_assessment"):
    return apply_proposals(repo, AppSettingsService(repo),
                           [CapProposal(cap_key=key, value=value, reason="r")], source)


def _caps(repo):
    return current_caps(repo, AppSettingsService(repo))


def _holding(symbol, value, regions, sectors):
    return EnrichedHolding(
        entry_id=1, profile_id="default", symbol=symbol, asset_id=symbol.lower(), name=symbol,
        entry_price=10.0, price_currency="EUR", notes="", added_at="2026-01-01", quantity=1,
        purchase_date=None, is_external=False, asset_type="stock", regions=regions,
        sectors=sectors, themes=[], current_price=10.0, current_value=value)


def _suggest(asset, holdings, caps):
    total = sum(h.current_value for h in holdings)
    summary = PortfolioSummary(
        profile_id="default", generated_at="now", holdings_count=len(holdings),
        holdings_with_quantity=len(holdings), total_cost_basis=total, total_current_value=total,
        total_unrealized_pnl=0, total_unrealized_pnl_pct=0, holdings=holdings,
        price_data_coverage=len(holdings), base_currency="EUR")
    allocation = AllocationBreakdown(
        profile_id="default", generated_at="now", total_market_value=total, by_asset_type=[],
        by_region=[], by_sector=[], by_theme=[], by_risk_level=[], base_currency="EUR")
    profile = UserProfile(display_name="T", age_range="30-39", risk_tolerance="aggressive",
                          investment_horizon="long", lump_sum_amount=10_000.0, monthly_budget=0.0)
    view = BlendedView(symbol=asset.symbol, as_of="2026-10-30", rating="Buy", conviction=0.6,
                       horizon_days=252)
    return suggest(view, asset, summary, allocation, profile, caps)


def test_override_binds_that_tag_only(repo):
    (row,) = _propose(repo, "region:Europe", 0.60)
    assert row["status"] == "applied" and row["old_value"] == 0.75  # tightening applies now
    caps = _caps(repo)
    assert caps["region:Europe"] == 0.60 and caps["region"] == 0.75

    # "diversified" sectors are ignored, so only the position and region caps can bind.
    holdings = [_holding("X", 68_000, ["Europe"], ["diversified"]),
                _holding("Y", 68_000, ["United States"], ["diversified"])]
    # P = 146k. Region 0.60 is not yet binding: Europe room 0.60·146k − 68k = 19.6k > position cap.
    eu = _suggest(_candidate("SIE.DE", ["Europe"], ["industrials"]), holdings, caps)
    assert eu.limiting_cap == "single_stock"
    _propose(repo, "region:Europe", 0.50)
    caps = _caps(repo)
    eu = _suggest(_candidate("SIE.DE", ["Europe"], ["industrials"]), holdings, caps)
    us = _suggest(_candidate("AAPL", ["United States"], ["diversified"]), holdings, caps)
    assert eu.limiting_cap == "region:Europe" and eu.amount == 5000.0  # 0.5·146k − 68k
    assert us.limiting_cap == "single_stock" and us.amount == 7300.0  # untouched by the override


def test_unknown_label_rejected(repo):
    assert _propose(repo, "region:Atlantis", 0.5) == []
    assert _propose(repo, "sector:nonsense", 0.2) == []
    assert _propose(repo, "region:", 0.5) == []
    assert _propose(repo, "country:Europe", 0.5) == []
    # An exact tag of the other dimension is not a region.
    assert canonical_label_key(repo, "region:technology") is None
    assert set(_caps(repo)) == {"single_stock", "sector_fund", "sector", "region"}


def test_label_match_is_exact_on_the_tag_not_a_substring(repo):
    # "energy" is a substring of the catalog tag "clean-energy" but not a tag itself.
    assert canonical_label_key(repo, "sector:energy") is None
    assert canonical_label_key(repo, "sector:clean-energy") == "sector:clean-energy"
    # Case-insensitive, stored in the catalog's spelling.
    assert canonical_label_key(repo, "region:united states") == "region:United States"


def test_ignored_labels_rejected(repo):
    assert _propose(repo, "sector:diversified", 0.2) == []  # tag exists in the catalog
    assert _propose(repo, "region:Global", 0.5) == []
    assert canonical_label_key(repo, "region:Global") is None


def test_bounds_hold(repo):
    # Floor 0.5 × BALANCED["region"] = 0.375; a lower proposal is clamped up to it.
    (row,) = _propose(repo, "region:Europe", 0.05)
    assert row["new_value"] == pytest.approx(0.5 * BALANCED["region"])
    # Loosening above the generic outer bound (0.85) pends, and approval clamps to the bound.
    (pending,) = _propose(repo, "region:Europe", 5.0)
    assert pending["status"] == "pending"
    approved = decide(repo, pending["change_id"], True)
    assert approved["new_value"] == pytest.approx(0.85)
    assert _caps(repo)["region:Europe"] == pytest.approx(0.85)


def test_loosening_pends_and_supersedes(repo):
    _propose(repo, "region:Europe", 0.50)
    (p1,) = _propose(repo, "region:Europe", 0.70)
    assert p1["status"] == "pending" and _caps(repo)["region:Europe"] == 0.50
    rows = _propose(repo, "region:Europe", 0.80)
    assert [r["status"] for r in rows] == ["superseded", "pending"]
    decide(repo, rows[1]["change_id"], True)
    assert _caps(repo)["region:Europe"] == pytest.approx(0.80)


def test_assessment_proposal_flows_through_apply_and_decide(repo):
    rows = apply_proposals(repo, AppSettingsService(repo), [
        CapProposal(cap_key="sector:technology", value=0.20, reason="tight"),
        CapProposal(cap_key="region:europe", value=0.80, reason="loose"),
    ], "ai_assessment")
    assert [(r["cap_key"], r["status"], r["source"]) for r in rows] == [
        ("sector:technology", "applied", "ai_assessment"),
        ("region:Europe", "pending", "ai_assessment")]
    assert _caps(repo)["sector:technology"] == 0.20 and "region:Europe" not in _caps(repo)
    decide(repo, rows[1]["change_id"], True)
    assert _caps(repo)["region:Europe"] == pytest.approx(0.80)


def test_rebalancing_target_clamped_to_label_override(repo):
    _propose(repo, "sector:technology", 0.20)
    idea = RebalancingIdea(area=RebalancingArea(dimension="sector", label="technology"),
                           direction="increase", target_pct=50.0, reason="r")
    assert _clamp_to_caps(idea, _caps(repo)).target_pct == 20.0


def test_removing_override_restores_generic_cap(repo):
    _propose(repo, "region:Europe", 0.50)
    row = remove_override(repo, AppSettingsService(repo), "region:europe")
    assert (row["source"], row["status"], row["new_value"]) == ("user", "applied", 0.0)
    assert "region:Europe" not in _caps(repo) and _caps(repo)["region"] == 0.75
    with pytest.raises(LookupError):
        remove_override(repo, AppSettingsService(repo), "region:Europe")
    with pytest.raises(LookupError):  # a generic key is not an override
        remove_override(repo, AppSettingsService(repo), "region")


def test_removed_override_stays_removed_after_generic_cap_changes(repo):
    _propose(repo, "region:Europe", 0.50)
    remove_override(repo, AppSettingsService(repo), "region:Europe")
    (row,) = _propose(repo, "region", 0.50)  # generic tightening applies now
    assert row["status"] == "applied"
    caps = _caps(repo)
    assert "region:Europe" not in caps and caps["region"] == 0.50
    holdings = [_holding("X", 68_000, ["Europe"], ["diversified"]),
                _holding("Y", 68_000, ["United States"], ["diversified"])]
    eu = _suggest(_candidate("SIE.DE", ["Europe"], ["industrials"]), holdings, caps)
    assert eu.limiting_cap == "region" and eu.amount == 5000.0  # 0.5·146k − 68k


def test_removing_override_supersedes_its_open_pending_change(repo):
    _propose(repo, "region:Europe", 0.50)
    (pending,) = _propose(repo, "region:Europe", 0.70)
    remove_override(repo, AppSettingsService(repo), "region:Europe")
    assert repo.open_pending_cap_changes() == {}
    with pytest.raises(Exception):  # the superseded row can no longer be approved
        decide(repo, pending["change_id"], True)


def test_caps_api_lists_overrides_and_delete_removes(repo):
    client = TestClient(create_app())
    _propose(repo, "region:United States", 0.50)
    body = client.get("/api/ai/caps").json()
    assert body["current"]["region:United States"] == 0.50 and body["current"]["region"] == 0.75
    assert client.delete("/api/ai/caps/override/region:Nowhere").status_code == 404
    assert client.delete("/api/ai/caps/override/region").status_code == 404
    resp = client.delete("/api/ai/caps/override/region:United%20States")
    assert resp.status_code == 200 and resp.json()["new_value"] == 0.0
    assert "region:United States" not in client.get("/api/ai/caps").json()["current"]
    assert client.delete("/api/ai/caps/override/region:United%20States").status_code == 404
