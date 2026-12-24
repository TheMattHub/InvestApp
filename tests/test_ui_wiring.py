"""Served-page checks for the small UI pieces in index.html (no browser)."""
import re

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


def test_removed_override_shown_as_removed(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    # R2-1: a label row's 0 is the removal sentinel; history and pending render it via _capVal.
    assert "function _capVal(k, v)" in html and "'removed'" in html
    assert "_capVal(h.cap_key, h.new_value)" in html and "_capVal(p.cap_key, p.new_value)" in html


def test_portfolio_tabs_have_panes_and_new_features_lead_to_each_other(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    page = html.split('<section id="page-portfolio"', 1)[1].split("</section>", 1)[0]
    tabs = re.findall(r'data-form-tab="(\w+)"', page)
    assert tabs == ["holdings", "trades", "mix", "plan", "limits"]
    assert all(f'id="ftab-{t}"' in page for t in tabs)
    # A finding about a limit opens the tab that shows the limits.
    assert "openPortfolioTab(f.tab)" in html
    # The import is offered wherever something owned can be added: dashboard, empty portfolio, dialog.
    assert html.count('onclick="openImport()"') == 3


def test_company_checks_are_in_the_chart_and_the_deep_dive(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    for place in ("trend-modal-checks", "dd-checks"):
        assert f'id="{place}"' in html and f"loadCompanyChecks('{place}', symbol" in html


def test_figures_follow_the_language_of_the_app(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    assert not re.findall(r"toLocale\w*String\((?!_LOCALE)", html)


def test_share_counts_and_prices_take_any_number_of_decimals(monkeypatch, tmp_path) -> None:
    html = _page(monkeypatch, tmp_path)
    boxes = re.findall(r'<input type="number"[^>]*name="(?:quantity|entry_price)"[^>]*>', html)
    assert len(boxes) >= 6 and all('step="any"' in box for box in boxes)
