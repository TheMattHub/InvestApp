"""Market context builder: macro, regional benchmark returns, regional median P/E."""
from datetime import date, timedelta
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import AssetCandidate, FundamentalsSnapshot, MacroDataPoint
from investapp.services import market_context
from investapp.storage import AppRepository, get_connection, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "mc.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


class FakeMacro:
    def get_context(self):
        return [MacroDataPoint(name="Fed Funds Rate", value="4.25", date="2026-10-01",
                               unit="% p.a.", source="FRED")]


class BoomMacro:
    def get_context(self):
        raise RuntimeError("network down")


def _price(symbol: str, day: date, price: float) -> None:
    with get_connection() as c:
        c.execute(
            "INSERT INTO asset_price_snapshots (symbol, recorded_at, price, price_currency,"
            " data_source) VALUES (?, ?, ?, 'USD', 'test')",
            (symbol, day.isoformat(), price),
        )


def _stock(symbol: str, regions: list[str]) -> AssetCandidate:
    return AssetCandidate(asset_id=symbol.lower(), symbol=symbol, name=symbol,
                          asset_type="stock", regions=regions, sectors=[], risk_level="balanced", notes="")


def _fund(repo, symbol: str, pe) -> None:
    repo.upsert_fundamentals(FundamentalsSnapshot(
        symbol=symbol, fetched_at="2026-10-01T00:00:00", kind="stock",
        metrics={"pe_trailing": pe}))


# P9-1: non-positive and missing P/E must not distort the regional median.
def test_median_pe_ignores_nonpositive_and_none(repo, monkeypatch):
    names = ["A", "B", "C", "D", "E"]
    monkeypatch.setattr(market_context, "load_catalog",
                        lambda: [_stock(n, ["United States"]) for n in names])
    for n, pe in zip(names, [10.0, 20.0, -5.0, 0.0, None]):
        _fund(repo, n, pe)
    ctx = market_context.build(repo, macro=FakeMacro())
    # R5: no raw sample count: a bare number like 412 could equal a holding amount and trip
    # the privacy backstop.
    assert ctx["valuations"]["United States"] == {"median_pe": 15.0}
    assert ctx["valuations"]["Europe"] == {"median_pe": None}


def test_missing_history_gives_none_returns(repo, monkeypatch):
    monkeypatch.setattr(market_context, "load_catalog", lambda: [])
    ctx = market_context.build(repo, macro=FakeMacro())
    assert ctx["regions"]["United States"] == {
        "benchmark": "CSPX.L", "return_3m": None, "return_12m": None}
    assert set(ctx["regions"]) == {"United States", "Europe", "Emerging Markets", "Global"}


def test_returns_from_stored_history(repo, monkeypatch):
    monkeypatch.setattr(market_context, "load_catalog", lambda: [])
    today = date.today()
    _price("CSPX.L", today - timedelta(days=365), 100.0)
    _price("CSPX.L", today - timedelta(days=91), 110.0)
    _price("CSPX.L", today, 121.0)
    us = market_context.build(repo, macro=FakeMacro())["regions"]["United States"]
    assert us["return_3m"] == pytest.approx(10.0)
    assert us["return_12m"] == pytest.approx(21.0)


def test_history_too_short_for_12m(repo, monkeypatch):
    monkeypatch.setattr(market_context, "load_catalog", lambda: [])
    today = date.today()
    _price("CSPX.L", today - timedelta(days=30), 100.0)
    _price("CSPX.L", today, 110.0)
    us = market_context.build(repo, macro=FakeMacro())["regions"]["United States"]
    assert us["return_3m"] is None and us["return_12m"] is None


def test_macro_mapping_and_failure(repo, monkeypatch):
    monkeypatch.setattr(market_context, "load_catalog", lambda: [])
    ctx = market_context.build(repo, macro=FakeMacro())
    assert ctx["macro"] == [{"name": "Fed Funds Rate", "value": "4.25",
                             "unit": "% p.a.", "as_of": "2026-10-01"}]
    assert market_context.build(repo, macro=BoomMacro())["macro"] == []
