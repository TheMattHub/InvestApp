"""AppSettingsService typed getters."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository, init_db


@pytest.fixture()
def svc(monkeypatch, tmp_path: Path) -> AppSettingsService:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "settings.db"))
    get_settings.cache_clear()
    init_db()
    yield AppSettingsService(AppRepository())
    get_settings.cache_clear()


@pytest.mark.parametrize("raw,expected", [("1", True), ("true", True), (" TRUE ", True),
                                          ("0", False), ("", False), ("no", False)])
def test_get_bool(svc, raw, expected):
    svc.save({"ai_share_portfolio_weights": raw})
    assert svc.get_bool("ai_share_portfolio_weights") is expected


def test_get_float_parses_and_falls_back(svc):
    svc.save({"ai_tier3_share_pct": "12.5"})
    assert svc.get_float("ai_tier3_share_pct", 0.0) == 12.5
    for bad in ("abc", "", "nan", "inf"):
        svc.save({"ai_tier3_share_pct": bad})
        assert svc.get_float("ai_tier3_share_pct", 7.0) == 7.0


def test_get_float_default_comes_from_key_map(svc):
    svc.save({"ai_monthly_budget_usd": "oops"})
    assert svc.get_float("ai_monthly_budget_usd") == 90.0


def test_get_int_parses_and_falls_back(svc):
    svc.save({"ai_segment_shortlist_size": "12"})
    assert svc.get_int("ai_segment_shortlist_size") == 12
    svc.save({"ai_segment_shortlist_size": "abc"})
    assert svc.get_int("ai_segment_shortlist_size") == 20  # the key's built-in default
    assert svc.get_int("ai_segment_shortlist_size", 5) == 5
