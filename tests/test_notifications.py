from investapp.models import NotificationPreferences
from investapp.services.notifications import NotificationService
from investapp.services.runtime import MonitoringWorkflow
from investapp.storage import AppRepository, init_db
from investapp.models import (
    InvestmentHorizon,
    InvestmentObjective,
    RiskTolerance,
    UserProfile,
)


def test_monitoring_spotlight_preview_includes_provider_link(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "spotlight-preview.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    from investapp.config import get_settings

    get_settings.cache_clear()
    try:
        init_db()
        repository = AppRepository()
        repository.save_profile(
            UserProfile(
                display_name="Matteo",
                age_range="25-34",
                country="Italy",
                base_currency="EUR",
                lump_sum_amount=12000,
                monthly_budget=600,
                risk_tolerance=RiskTolerance.growth,
                investment_horizon=InvestmentHorizon.long,
                objectives=[InvestmentObjective.wealth_growth],
                preferred_regions=["Europe", "United States"],
                preferred_sectors=["financials"],
                preferred_assets=["etf", "stock"],
                trading_platforms=["degiro", "fineco"],
                notification_preferences=NotificationPreferences(
                    telegram_enabled=True,
                    telegram_chat_id="123456789",
                ),
            )
        )

        workflow = MonitoringWorkflow()
        workflow.run_monitoring_cycle()
        spotlight = workflow.build_monitoring_spotlight_preview().spotlight

        assert spotlight is not None
        assert spotlight.provider_link.startswith("https://")
        assert "overall" in spotlight.body
        assert "Available on" in spotlight.body
    finally:
        get_settings.cache_clear()


def test_monitoring_spotlight_delivery_skips_without_bot_token(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "spotlight-delivery.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    monkeypatch.setenv("INVESTAPP_TELEGRAM_BOT_TOKEN", "")
    from investapp.config import get_settings

    get_settings.cache_clear()
    try:
        init_db()
        repository = AppRepository()
        repository.save_profile(
            UserProfile(
                display_name="Matteo",
                age_range="25-34",
                country="Italy",
                base_currency="EUR",
                lump_sum_amount=12000,
                monthly_budget=600,
                risk_tolerance=RiskTolerance.balanced,
                investment_horizon=InvestmentHorizon.long,
                objectives=[InvestmentObjective.wealth_growth],
                preferred_regions=["Europe"],
                preferred_sectors=["technology"],
                preferred_assets=["etf", "stock"],
                notification_preferences=NotificationPreferences(
                    telegram_enabled=True,
                    telegram_chat_id="123456789",
                ),
            )
        )

        result = MonitoringWorkflow().run_monitoring_spotlight_delivery()

        # Spotlight is skipped when bot token is absent — no delivery record is created.
        assert result.status == "skipped"
        assert not result.delivery_sent
    finally:
        get_settings.cache_clear()
