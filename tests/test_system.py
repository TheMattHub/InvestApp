from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings


def test_provider_summary_endpoint_returns_screening_metadata(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "system-provider.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        client = TestClient(create_app())
        response = client.get("/api/system/providers")

        assert response.status_code == 200
        payload = response.json()
        assert payload["provider_status"]["provider_name"]  # any non-empty name is valid
        assert payload["universe_size"] >= payload["screened_count"] >= 1
    finally:
        get_settings.cache_clear()


def test_monitoring_board_endpoint_returns_overall_and_category_ranks(
    monkeypatch,
    tmp_path,
) -> None:
    database_path = tmp_path / "monitoring-board.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        client = TestClient(create_app())
        response = client.get("/api/recommendations/board")

        assert response.status_code == 200
        board = response.json()["board"]
        assert board["overall"]
        assert board["overall"][0]["overall_rank"] == 1
        assert board["categories"]
    finally:
        get_settings.cache_clear()
