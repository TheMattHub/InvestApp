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


def test_removed_override_shown_as_removed_and_folds_reopen_on_desktop(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    # R2-1: a label row's 0 is the removal sentinel; history and pending render it via _capVal.
    assert "function _capVal(k, v)" in html and "'removed'" in html
    assert "_capVal(h.cap_key, h.new_value)" in html and "_capVal(p.cap_key, p.new_value)" in html
    # R2-6: widening to desktop reopens the folds (their summary is not clickable there).
    assert "matchMedia('(max-width: 640px)').addEventListener('change'" in html
    assert "d.open = true" in html
