"""Served-page checks for the small UI pieces in index.html (no browser)."""
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings


def _page(monkeypatch, tmp_path) -> str:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "ui.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()
    try:
        return TestClient(create_app()).get("/").text
    finally:
        get_settings.cache_clear()


def test_page_has_entry_rate_label_override_list_search_style_and_hash_routing(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    assert "at purchase-date rate" in html and "cost_at_today_fx_count" in html
    assert "at today's exchange rate" not in html
    assert "function renderCapOverrides" in html and "/api/ai/caps/override/" in html
    assert 'input[type="search"],' in html.split('input[type="number"],', 1)[1][:80]
    assert "addEventListener('hashchange'" in html
