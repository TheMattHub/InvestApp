"""Served-page checks for the phone layout (U2).

The real layout check (no horizontal scroll at 360/390/430 px) needs a browser and is
done by hand; these tests guard the markup and CSS rules that layout depends on.
"""

import re

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings


@pytest.fixture()
def page_html(monkeypatch, tmp_path) -> str:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "phone.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()
    try:
        response = TestClient(create_app()).get("/")
        assert response.status_code == 200
        yield response.text
    finally:
        get_settings.cache_clear()


def _media_css(html: str, width: int) -> str:
    """All rule text inside `@media (max-width: <width>px)` blocks."""
    blocks = []
    for m in re.finditer(rf"@media \(max-width: {width}px\) \{{", html):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(html[i], 0)
            i += 1
        blocks.append(html[m.end():i])
    return "\n".join(blocks)


def test_viewport_meta(page_html: str) -> None:
    assert '<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />' in page_html


def test_bottom_tab_bar_has_five_tabs(page_html: str) -> None:
    bar = re.search(r'<nav class="tabbar".*?</nav>', page_html, re.S).group(0)
    tabs = re.findall(r'class="tab-btn" data-tab="(\w+)"', bar)
    assert tabs == ["dashboard", "portfolio", "markets", "assistant", "more"]


def test_more_sheet_lists_remaining_pages(page_html: str) -> None:
    sheet = re.search(r'<div id="more-sheet".*?</div>', page_html, re.S).group(0)
    rows = re.findall(r'class="more-row" data-tab="(\w+)"', sheet)
    assert rows == ["watchlist", "news", "practice", "trading", "profile", "notifications", "system", "data", "config"]
    # Markets leads to the watchlist where the sidebar is gone.
    assert 'class="btn btn-ghost only-tabbar" href="#watchlist"' in page_html


def test_tablet_media_query_uses_tab_bar(page_html: str) -> None:
    """U2-3: up to 960 px the labelled bottom tab bar replaces the sidebar (no icon rail)."""
    css = _media_css(page_html, 960)
    assert css, "no tablet media query"
    # Tab bar shown, sidebar hidden, bottom space reserved for the bar and the notch.
    assert ".sidebar { display: none; }" in css
    assert ".tabbar {" in css and ".more-sheet.open" in css
    assert "env(safe-area-inset-bottom)" in css
    assert "#build-toast" in css
    # The old 60 px icon rail is gone.
    assert "margin-left: 60px" not in page_html
    assert "width: 60px" not in css
    # Phone-only density rules stay out of the tablet block.
    assert "over-cap" not in css and "min-height: 40px" not in css


def test_phone_media_query_rules(page_html: str) -> None:
    css = _media_css(page_html, 640)
    assert css, "no phone media query"
    # Grid tracks that cannot grow past the screen.
    assert "minmax(0, 1fr)" in css
    # 40 px touch targets and full-screen modals.
    assert "min-height: 40px" in css
    assert ".trend-modal, .pam-box" in css
    # Board rows past the cap are hidden at every width; "Show more" raises the cap.
    assert ".market-board-entry.over-cap { display: none" in page_html.split("@media")[0]


def test_profile_grid_uses_class_not_inline_columns(page_html: str) -> None:
    assert 'class="grid-2-profile"' in page_html
    assert "grid-template-columns:1fr 300px" not in page_html


def test_tabular_digits_on_numbers(page_html: str) -> None:
    assert "font-variant-numeric: tabular-nums" in page_html


def test_practice_and_automatic_trading_sit_with_the_everyday_pages(page_html: str) -> None:
    """Beside the Assistant, not under Manage, and never worded so as to be taken for real money."""
    everyday = re.search(r'<div class="sidebar-nav">(.*?)<div class="nav-group">', page_html, re.S).group(1)
    assert re.findall(r'data-target="(\w+)"', everyday)[-3:] == ["assistant", "practice", "trading"]
    for name in ("practice", "trading"):
        page = re.search(rf'<section id="page-{name}".*?</section>', page_html, re.S).group(0)
        assert "pretend money" in page.lower()
        assert not re.search(r"virtual|simulated", page, re.I)
    assert "<h1>Automatic trading</h1>" in page_html
