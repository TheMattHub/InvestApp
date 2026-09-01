"""Unit tests for AppRepository — covers CRUD for every major table."""
from datetime import date, timedelta
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import (
    InvestmentHorizon,
    InvestmentObjective,
    NotificationPreferences,
    RiskTolerance,
    UserProfile,
)
from investapp.storage import AppRepository, DEFAULT_PROFILE_ID, init_db


def _minimal_profile(**overrides) -> UserProfile:
    defaults = dict(
        display_name="Test User",
        age_range="35-44",
        country="Italy",
        base_currency="EUR",
        lump_sum_amount=10_000,
        monthly_budget=500,
        risk_tolerance=RiskTolerance.balanced,
        investment_horizon=InvestmentHorizon.long,
        objectives=[InvestmentObjective.wealth_growth],
        preferred_regions=["Europe"],
        preferred_sectors=["technology"],
        preferred_assets=["etf", "stock"],
        notification_preferences=NotificationPreferences(),
    )
    defaults.update(overrides)
    return UserProfile(**defaults)


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def test_profile_save_and_overwrite(repo: AppRepository) -> None:
    repo.save_profile(_minimal_profile(display_name="Marco"))
    result = repo.get_profile(DEFAULT_PROFILE_ID)
    assert result is not None
    saved, updated_at = result
    assert saved.display_name == "Marco"
    assert saved.risk_tolerance == RiskTolerance.balanced
    assert updated_at is not None

    repo.save_profile(_minimal_profile(display_name="Second"))
    saved, _ = repo.get_profile(DEFAULT_PROFILE_ID)
    assert saved.display_name == "Second"


def test_get_profile_returns_none_when_missing(repo: AppRepository) -> None:
    assert repo.get_profile("nonexistent") is None


def test_watchlist_add_and_check(repo: AppRepository) -> None:
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID,
        symbol="VWCE",
        name="Vanguard FTSE All-World",
        asset_id="VWCE.DE",
        entry_price=120.5,
        price_currency="EUR",
        notes="Core holding",
    )
    assert entry is not None
    assert entry.symbol == "VWCE"
    assert entry.entry_price == 120.5

    watchlist = repo.get_watchlist(DEFAULT_PROFILE_ID)
    assert len(watchlist) == 1
    assert watchlist[0].symbol == "VWCE"
    assert repo.is_on_watchlist(DEFAULT_PROFILE_ID, "VWCE") is True
    assert repo.is_on_watchlist(DEFAULT_PROFILE_ID, "MSFT") is False


def test_add_duplicate_watchlist_symbol_returns_none(repo: AppRepository) -> None:
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "VWCE", "Vanguard FTSE", "VWCE.DE")
    duplicate = repo.add_to_watchlist(DEFAULT_PROFILE_ID, "VWCE", "Duplicate", "VWCE.DE")
    assert duplicate is None
    assert len(repo.get_watchlist(DEFAULT_PROFILE_ID)) == 1


def test_remove_from_watchlist(repo: AppRepository) -> None:
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "SPY", "S&P 500 ETF", "SPY.US")
    assert repo.remove_from_watchlist(DEFAULT_PROFILE_ID, "SPY") is True
    assert repo.get_watchlist(DEFAULT_PROFILE_ID) == []


def test_remove_nonexistent_watchlist_entry_returns_false(repo: AppRepository) -> None:
    assert repo.remove_from_watchlist(DEFAULT_PROFILE_ID, "GHOST") is False


def test_save_and_retrieve_holding_metadata(repo: AppRepository) -> None:
    entry = repo.add_to_watchlist(DEFAULT_PROFILE_ID, "VWCE", "Vanguard", "VWCE.DE")
    assert entry is not None

    repo.save_holding_metadata(
        entry_id=entry.entry_id,
        quantity=50.0,
        purchase_date="2024-01-15",
        is_external=True,
        asset_type="etf",
        regions=["Europe", "United States"],
        sectors=["diversified"],
        themes=["passive"],
    )

    meta_map = repo.get_all_holding_metadata(DEFAULT_PROFILE_ID)
    assert entry.entry_id in meta_map
    meta = meta_map[entry.entry_id]
    assert meta.quantity == 50.0
    assert meta.purchase_date == "2024-01-15"
    assert meta.is_external is True
    assert "Europe" in meta.regions


def test_holding_metadata_upsert(repo: AppRepository) -> None:
    entry = repo.add_to_watchlist(DEFAULT_PROFILE_ID, "VWCE", "Vanguard", "VWCE.DE")
    assert entry is not None

    repo.save_holding_metadata(entry_id=entry.entry_id, quantity=10.0)
    repo.save_holding_metadata(entry_id=entry.entry_id, quantity=25.0)

    meta_map = repo.get_all_holding_metadata(DEFAULT_PROFILE_ID)
    assert meta_map[entry.entry_id].quantity == 25.0


def test_latest_price_snapshot(repo: AppRepository) -> None:
    repo.save_price_snapshot("VWCE", 100.0, "EUR", None, "stooq")
    repo.save_price_snapshot("VWCE", 110.0, "EUR", 1.2, "stooq")
    snapshot = repo.get_latest_price_snapshot("VWCE")
    assert snapshot is not None
    assert snapshot.price == 110.0
    assert snapshot.price_currency == "EUR"


def test_get_price_history_returns_range(repo: AppRepository) -> None:
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    repo.save_price_snapshot("SPY", 500.0, "USD", 0.3, "yahoo")
    history = repo.get_price_history("SPY", yesterday, today)
    assert len(history) == 1
    assert history[0].price == 500.0


def test_get_price_history_unknown_symbol_returns_empty(repo: AppRepository) -> None:
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    assert repo.get_price_history("GHOST", yesterday, today) == []


def test_alert_create_and_dedupe(repo: AppRepository) -> None:
    first = repo.create_alert_if_new(
        profile_id=DEFAULT_PROFILE_ID,
        dedupe_key="day:key1",
        title="Test Alert",
        severity="high",
        message="Something happened.",
        channels=["email"],
    )
    assert first is not None
    assert first.title == "Test Alert"

    # Same dedupe_key → suppressed.
    duplicate = repo.create_alert_if_new(
        DEFAULT_PROFILE_ID, "day:key1", "Test Alert", "high", "Something happened.", ["email"]
    )
    assert duplicate is None

    alerts = repo.list_alerts()
    assert len(alerts) == 1
    assert alerts[0].severity == "high"


def test_list_alerts_with_hours_filter(repo: AppRepository) -> None:
    repo.create_alert_if_new(DEFAULT_PROFILE_ID, "k1", "Recent", "info", "recent", ["email"])
    assert len(repo.list_alerts(hours=24)) == 1


def test_job_run_lifecycle(repo: AppRepository) -> None:
    run_id = repo.start_job_run("monitoring_cycle")
    assert isinstance(run_id, int)

    repo.finish_job_run(run_id, status="success", result={"count": 5})
    jobs = repo.list_job_runs(limit=5)
    assert jobs
    assert jobs[0].status == "success"


def test_setting_save_and_retrieve_all(repo: AppRepository) -> None:
    repo.save_settings({"market_provider": "demo", "smtp_host": "smtp.example.com"})
    assert repo.get_setting("market_provider") == "demo"

    all_settings = repo.get_all_settings()
    assert all_settings["market_provider"] == "demo"
    assert all_settings["smtp_host"] == "smtp.example.com"


def test_get_setting_returns_none_when_missing(repo: AppRepository) -> None:
    assert repo.get_setting("nonexistent_key") is None
