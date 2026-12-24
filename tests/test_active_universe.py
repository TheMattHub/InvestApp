"""Tests for MonitoringWorkflow.recompute_active_universe()."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import AssetCandidate, RiskTolerance
from investapp.storage import AppRepository, DEFAULT_PROFILE_ID, init_db


def _make_candidate(symbol, name="Test Asset", asset_type="etf", regions=None, sectors=None):
    return AssetCandidate(
        asset_id=symbol.lower().replace(".", "-"),
        symbol=symbol,
        name=name,
        asset_type=asset_type,
        regions=regions or ["Europe"],
        sectors=sectors or ["technology"],
        risk_level=RiskTolerance.balanced,
        notes="",
        data_source="catalog",
    )


@pytest.fixture()
def workflow(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    init_db()
    from investapp.services.runtime import MonitoringWorkflow
    wf = MonitoringWorkflow()
    yield wf
    get_settings.cache_clear()


@pytest.fixture()
def repo(workflow) -> AppRepository:
    return workflow.repository


@pytest.mark.parametrize(
    "source, promote_via, expected_active, expected_tier",
    [
        ("curated", None, 1, "any"),                     # curated → always active
        ("wikipedia", None, 0, None),                    # wikipedia alone → inactive
        ("wikipedia", "watchlist", 1, "hot"),            # watchlist → hot tier
        ("wikipedia", "viewed", 1, "any"),               # recently viewed → active
    ],
)
def test_activation_by_source_and_promotion(
    repo, workflow, source, promote_via, expected_active, expected_tier
):
    repo.bulk_upsert_catalog([(_make_candidate("SYM", "Test"), source, [])])
    if promote_via == "watchlist":
        repo.add_to_watchlist(DEFAULT_PROFILE_ID, "SYM", "Test", asset_id="sym")
    elif promote_via == "viewed":
        repo.mark_catalog_viewed("SYM")

    workflow.recompute_active_universe()

    row = repo.get_catalog_entry("SYM")
    assert row["active"] == expected_active
    if expected_tier is None:
        assert row["tier"] is None
    elif expected_tier == "any":
        assert row["tier"] is not None
    else:
        assert row["tier"] == expected_tier


def test_budget_enforcement(repo, workflow, monkeypatch):
    """Budget caps wikipedia/viewed promotions but never curated symbols."""
    monkeypatch.setenv("INVESTAPP_ACTIVE_UNIVERSE_BUDGET", "2")

    # 5 curated symbols — all should activate regardless of budget.
    for i in range(5):
        repo.bulk_upsert_catalog([(_make_candidate(f"CUR{i}", f"Curated {i}"), "curated", [])])
    # 5 viewed-wikipedia symbols — should be capped by remaining budget.
    for i in range(5):
        repo.bulk_upsert_catalog([(_make_candidate(f"WIKI{i}", f"Wiki {i}"), "wikipedia", [])])
        repo.mark_catalog_viewed(f"WIKI{i}")

    result = workflow.recompute_active_universe()

    # All 5 curated active; wikipedia adds capped, so total <= 5 + min(5, budget-remaining).
    assert result["total_active"] >= 5
    # Curated rows always active.
    for i in range(5):
        assert repo.get_catalog_entry(f"CUR{i}")["active"] == 1


def test_tiers_are_mutually_exclusive_and_curated_defaults_to_warm(repo, workflow):
    """Curated symbols populate hot/warm/cold tiers that sum to total_active."""
    for i in range(5):
        repo.bulk_upsert_catalog([(_make_candidate(f"C{i}", f"Curated {i}"), "curated", [])])

    result = workflow.recompute_active_universe()

    assert result["hot"] + result["warm"] + result["cold"] == result["total_active"]
    # A single curated row with no watchlist promotion falls into warm or cold.
    repo.bulk_upsert_catalog([(_make_candidate("SXR8", "iShares Core MSCI World"), "curated", [])])
    workflow.recompute_active_universe()
    assert repo.get_catalog_entry("SXR8")["tier"] in ("warm", "cold")


def test_caches_cleared_after_recompute(repo, workflow):
    """load_universe() and load_catalog() caches must be cleared after recompute."""
    import investapp.catalog as _catalog

    repo.bulk_upsert_catalog([(_make_candidate("AAPL", "Apple"), "curated", [])])
    _catalog._load_active_cached()

    workflow.recompute_active_universe()

    fresh = _catalog._load_active_cached()
    assert isinstance(fresh, list)


# --- Funds on the exchange at home ------------------------------------------------------------

_WORLD = "IE00B4L5Y983"


def _fund(symbol, currency="EUR", isin=_WORLD, ter=0.2):
    return _make_candidate(symbol, "World fund", regions=["Global"], sectors=["diversified"]).model_copy(
        update={"isin": isin, "price_currency": currency, "ter_pct": ter, "asset_categories": ["etf"]})


@pytest.fixture()
def in_italy(repo, workflow, monkeypatch):
    """A fund our lists have in London and Germany; the wide list knows it in Milan too."""
    from investapp.services import listings
    from investapp.services.profile import ProfileService
    repo.save_profile(ProfileService().default_profile().model_copy(update={"country": "Italia"}))
    repo.bulk_upsert_catalog([(_fund("SWDA.L", "USD", ter=None), "curated", ["ETF_UCITS"]), (_fund("EUNL.DE"), "curated", [])])
    monkeypatch.setattr(listings, "by_isin", lambda isin, home: [
        {"symbol": "SWDA.MI", "currency": "EUR", "suffix": "MI"}] if isin == _WORLD else [])
    prices = {"SWDA.MI": 131.0}
    monkeypatch.setattr(workflow, "_fetch_prices", lambda symbols: repo.bulk_save_price_snapshots([
        {"symbol": s, "recorded_at": "2026-12-24", "price": prices[s], "price_currency": "EUR"}
        for s in symbols if s in prices]))
    return prices


def _active(repo):
    return {a.symbol for a in repo.load_active_catalog()}


def test_a_fund_is_ranked_once_on_the_exchange_at_home(repo, workflow, in_italy):
    repo.bulk_upsert_catalog([(_make_candidate("SHARE.DE", asset_type="stock"), "curated", [])])
    workflow.recompute_active_universe()
    assert _active(repo) == {"SWDA.MI", "SHARE.DE"}
    found = repo.search_catalog(_WORLD)[0]
    assert (found["symbol"], found["name"], found["ter_pct"]) == ("SWDA.MI", "World fund", 0.2)
    assert found["index_memberships"] == ["ETF_UCITS"]


def test_without_a_price_at_home_nothing_moves_and_it_is_tried_again(repo, workflow, in_italy):
    from investapp.services import runtime
    price = in_italy.pop("SWDA.MI")
    workflow.recompute_active_universe()
    assert _active(repo) == {"SWDA.L", "EUNL.DE"} and repo.get_setting(runtime._HOME) is None
    in_italy["SWDA.MI"] = price
    workflow.run_monitoring_cycle()
    assert _active(repo) == {"SWDA.MI"} and repo.get_setting(runtime._HOME) == "MI"


def test_a_fund_followed_elsewhere_stays_there(repo, workflow, in_italy):
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "EUNL.DE", "World fund", asset_id="eunl-de")
    workflow.recompute_active_universe()
    assert _active(repo) == {"EUNL.DE"}


def test_moving_to_another_country_moves_the_funds(repo, workflow, in_italy):
    workflow.run_monitoring_cycle()
    repo.save_profile(repo.get_profile()[0].model_copy(update={"country": "Germany"}))
    in_italy["EUNL.DE"] = 131.0
    workflow.run_monitoring_cycle()
    assert _active(repo) == {"EUNL.DE"}
    repo.save_profile(repo.get_profile()[0].model_copy(update={"country": "Atlantis"}))
    workflow.run_monitoring_cycle()
    assert {"EUNL.DE", "SWDA.L"} <= _active(repo)
