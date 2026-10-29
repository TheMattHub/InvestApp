"""Decision log storage, analyst interface and benchmark mapping."""
import csv
from pathlib import Path

import pytest

from investapp.config import PROJECT_ROOT, get_settings
from investapp.services.analysis.base import DEFAULT_BENCHMARK, _BENCHMARKS, benchmark_for
from investapp.storage import AppRepository, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "analysis.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _row(symbol="AAPL", source="blend", created_at=None, **kw):
    row = {"symbol": symbol, "source": source, "rating": "Buy", "conviction": 0.6,
           "horizon_days": 252, "benchmark": "CSPX.L", "cache_key": f"{symbol}-{source}",
           "data_gaps": ["no_segments"], "cost_usd": 0.01}
    if created_at:
        row["created_at"] = created_at
    row.update(kw)
    return row


def test_insert_and_lookup_by_cache_key(repo):
    decision_id = repo.insert_ai_decision(_row())
    found = repo.latest_decision_by_cache_key("AAPL-blend")
    assert found["decision_id"] == decision_id
    assert found["data_gaps"] == ["no_segments"]
    assert found["thesis"] == ""
    assert repo.latest_decision_by_cache_key("missing") is None


def test_latest_decisions_newest_per_symbol_with_source_filter(repo):
    repo.insert_ai_decision(_row("AAPL", "blend", "2026-01-01T00:00:00", conviction=0.1))
    repo.insert_ai_decision(_row("AAPL", "blend", "2026-02-01T00:00:00", conviction=0.9,
                                 cache_key="k2"))
    repo.insert_ai_decision(_row("AAPL", "garp", "2026-03-01T00:00:00", conviction=0.2,
                                 cache_key="k3"))
    repo.insert_ai_decision(_row("MSFT", "blend", "2026-01-05T00:00:00"))
    assert repo.latest_decisions([]) == {}
    all_latest = repo.latest_decisions(["AAPL", "MSFT"])
    assert all_latest["AAPL"]["source"] == "garp"
    blend = repo.latest_decisions(["AAPL", "MSFT", "NVDA"], source="blend")
    assert blend["AAPL"]["conviction"] == 0.9
    assert set(blend) == {"AAPL", "MSFT"}


def test_benchmark_mapping_order():
    assert benchmark_for(["Europe", "Global"]) == "EXSA.DE"
    assert benchmark_for(["Emerging Markets", "Europe"]) == "EXSA.DE"  # mapping order wins
    assert benchmark_for(["Europe", "United States"]) == "CSPX.L"
    assert benchmark_for(["Asia"]) == "SWDA.L"
    assert benchmark_for([]) == "SWDA.L"


def test_every_benchmark_is_in_a_curated_csv():
    symbols = set()
    for path in (PROJECT_ROOT / "data" / "universes").glob("*.csv"):
        with path.open(encoding="utf-8", newline="") as f:
            symbols.update(r["symbol"] for r in csv.DictReader(f))
    for bench in [b for _, b in _BENCHMARKS] + [DEFAULT_BENCHMARK]:
        assert bench in symbols
