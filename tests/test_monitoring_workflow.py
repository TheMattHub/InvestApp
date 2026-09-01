from pathlib import Path

from investapp.config import get_settings
from investapp.models import (
    InvestmentHorizon,
    InvestmentObjective,
    NotificationPreferences,
    RiskTolerance,
    UserProfile,
)
from investapp.services.runtime import MonitoringWorkflow
from investapp.storage import AppRepository, init_db


def test_monitoring_cycle_persists_snapshot_and_alerts(monkeypatch, tmp_path: Path) -> None:
    database_path = tmp_path / "investapp-test.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        init_db()
        repository = AppRepository()
        repository.save_profile(
            UserProfile(
                display_name="Marco",
                age_range="35-44",
                country="Italy",
                base_currency="EUR",
                lump_sum_amount=10000,
                monthly_budget=500,
                risk_tolerance=RiskTolerance.balanced,
                investment_horizon=InvestmentHorizon.long,
                objectives=[
                    InvestmentObjective.wealth_growth,
                    InvestmentObjective.diversification,
                ],
                preferred_regions=["Europe", "United States"],
                preferred_sectors=["technology"],
                preferred_assets=["etf", "stock", "bond"],
                excluded_sectors=["tobacco"],
                dividend_preference=False,
                esg_preference=True,
                notification_preferences=NotificationPreferences(
                    email_enabled=True,
                    email_address="marco@example.com",
                    daily_digest_enabled=True,
                    instant_alerts_enabled=True,
                ),
            )
        )

        # A watchlist symbol outside the screened universe exercises the
        # enrichment path in _enrich_watchlist_symbols.
        repository.add_to_watchlist(
            profile_id="default",
            symbol="ZZZZ-NOT-IN-UNIVERSE",
            name="Not In Universe Inc.",
        )

        workflow = MonitoringWorkflow()
        result = workflow.run_monitoring_cycle()

        assert result.status == "completed"
        assert result.snapshot_id is not None
        assert result.recommendations_count > 0
        assert result.provider_status is not None
        assert result.provider_status.provider_name  # any configured provider is valid

        latest_snapshot = repository.get_latest_snapshot()
        assert latest_snapshot is not None
        assert latest_snapshot.snapshot_id == result.snapshot_id

        alerts = repository.list_alerts()
        assert alerts
    finally:
        get_settings.cache_clear()


def test_daily_digest_delivery_records_skipped_email(monkeypatch, tmp_path: Path) -> None:
    database_path = tmp_path / "investapp-digest-test.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_SMTP_HOST", "")
    get_settings.cache_clear()

    try:
        init_db()
        repository = AppRepository()
        repository.save_profile(
            UserProfile(
                display_name="Marco",
                age_range="35-44",
                country="Italy",
                base_currency="EUR",
                lump_sum_amount=10000,
                monthly_budget=500,
                risk_tolerance=RiskTolerance.balanced,
                investment_horizon=InvestmentHorizon.long,
                objectives=[InvestmentObjective.wealth_growth],
                preferred_regions=["Europe"],
                preferred_sectors=["technology"],
                preferred_assets=["etf", "stock"],
                notification_preferences=NotificationPreferences(
                    email_enabled=True,
                    email_address="marco@example.com",
                    daily_digest_enabled=True,
                    instant_alerts_enabled=False,
                ),
            )
        )

        workflow = MonitoringWorkflow()
        workflow.run_monitoring_cycle()
        result = workflow.run_daily_digest_delivery()

        assert result.status == "completed"
        assert result.deliveries_created == 1
        assert result.deliveries_skipped == 1

        deliveries = repository.list_notification_deliveries()
        assert deliveries
        assert deliveries[0].channel == "email"
    finally:
        get_settings.cache_clear()
