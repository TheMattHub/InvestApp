from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings


def test_dashboard_profile_save_and_digest_flow(monkeypatch, tmp_path) -> None:
    """End-to-end UI flow: profile save creates a snapshot, then digest records a delivery."""
    database_path = tmp_path / "dashboard.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        client = TestClient(create_app())

        response = client.post(
            "/dashboard/profile",
            data={
                "display_name": "Marco",
                "age_range": "35-44",
                "country": "Italy",
                "base_currency": "EUR",
                "lump_sum_amount": "15000",
                "monthly_budget": "750",
                "risk_tolerance": "balanced",
                "investment_horizon": "long",
                "objectives": ["wealth_growth", "diversification"],
                "preferred_regions": ["Europe", "United States"],
                "preferred_sectors": ["technology"],
                "preferred_assets": ["etf", "stock", "bond"],
                "trading_platforms": ["degiro", "fineco"],
                "excluded_sectors": "tobacco",
                "email_enabled": "true",
                "email_address": "marco@example.com",
                "daily_digest_enabled": "true",
                "instant_alerts_enabled": "true",
                "esg_preference": "true",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"].startswith("/?")

        profile_response = client.get("/api/profile/default")
        assert profile_response.status_code == 200
        profile = profile_response.json()["profile"]
        assert profile["display_name"] == "Marco"
        assert profile["notification_preferences"]["email_address"] == "marco@example.com"
        assert profile["trading_platforms"] == ["degiro", "fineco"]

        recommendation_response = client.get("/api/recommendations/latest")
        assert recommendation_response.status_code == 200
        assert recommendation_response.json()["snapshot"] is not None

        # Now trigger the digest action.
        digest_response = client.post("/dashboard/digest", follow_redirects=False)
        assert digest_response.status_code == 303

        digest_preview = client.get("/api/alerts/digest-preview").json()
        assert digest_preview["digest"]["monitoring_board"] is not None

        deliveries = client.get("/api/alerts/deliveries").json()["deliveries"]
        assert deliveries
        assert deliveries[0]["channel"] == "email"
        assert deliveries[0]["status"] in {"skipped", "failed", "sent"}
    finally:
        get_settings.cache_clear()


def test_dashboard_home_renders(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "dashboard-home.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        client = TestClient(create_app())
        response = client.get("/")

        assert response.status_code == 200
        for page in ("dashboard", "portfolio", "markets", "watchlist", "news",
                     "profile", "notifications", "system", "data", "config"):
            assert f'<section id="page-{page}"' in response.text
        assert "Risk capacity" in response.text
        assert "Data sources" in response.text
        assert "Next Telegram spotlight" in response.text
    finally:
        get_settings.cache_clear()


def test_notification_setup_endpoint_reports_missing_provider(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "notification-setup.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_SMTP_HOST", "")
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        client = TestClient(create_app())
        client.post(
            "/dashboard/profile",
            data={
                "display_name": "Matteo",
                "age_range": "25-34",
                "country": "Italy",
                "base_currency": "EUR",
                "lump_sum_amount": "12000",
                "monthly_budget": "600",
                "risk_tolerance": "aggressive",
                "investment_horizon": "long",
                "objectives": ["wealth_growth"],
                "preferred_regions": ["Europe"],
                "preferred_sectors": ["technology"],
                "preferred_assets": ["etf", "stock"],
                "email_enabled": "true",
                "email_address": "matteo@example.com",
                "daily_digest_enabled": "true",
            },
        )

        response = client.get("/api/alerts/setup")
        assert response.status_code == 200
        items = response.json()["items"]
        email_item = next(item for item in items if item["channel"] == "email")
        assert email_item["status"] == "needs_provider"
    finally:
        get_settings.cache_clear()
