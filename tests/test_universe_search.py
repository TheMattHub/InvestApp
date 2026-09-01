"""Phase 4 tests — /api/universe/search and /api/universe/indices endpoints."""
import pytest
from fastapi.testclient import TestClient

from investapp.config import get_settings
from investapp.models import AssetCandidate, RiskTolerance
from investapp.storage import AppRepository, init_db


def _make_candidate(symbol, name="Corp", isin=None):
    return AssetCandidate(
        asset_id=symbol.lower(),
        symbol=symbol,
        name=name,
        asset_type="stock",
        regions=["Europe"],
        sectors=["financials"],
        risk_level=RiskTolerance.balanced,
        notes="",
        data_source="catalog",
        isin=isin,
    )


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# search_catalog / search endpoint
# ---------------------------------------------------------------------------

# Repo-layer search filter coverage (verified-only, index filter, by-symbol/by-name) lives in
# tests/test_asset_catalog.py — this file owns the HTTP-endpoint + active/inactive ordering tests.


def test_search_result_active_field_reflects_catalog_state(repo):
    cand = _make_candidate("ACT1", "Active Corp")
    repo.bulk_upsert_catalog([(cand, "curated", [])])
    repo.set_catalog_active_tier("ACT1", "hot")

    results = repo.search_catalog("ACT1", verified_only=True, limit=5)
    assert results[0]["active"] is True
    assert results[0]["tier"] == "hot"


def test_search_index_memberships_populated(repo):
    cand = _make_candidate("MC.PA", "LVMH")
    repo.bulk_upsert_catalog([(cand, "curated", ["CAC_40", "STOXX_50"])])

    results = repo.search_catalog("MC.PA", verified_only=True, limit=5)
    assert len(results) == 1
    memberships = results[0]["index_memberships"]
    assert "CAC_40" in memberships
    assert "STOXX_50" in memberships


def test_search_limit_respected(repo):
    for i in range(10):
        cand = _make_candidate(f"SYM{i}", f"Symbol {i}")
        repo.bulk_upsert_catalog([(cand, "curated", [])])

    results = repo.search_catalog("", verified_only=True, limit=3)
    assert len(results) == 3


def test_search_active_results_ordered_first(repo):
    inactive = _make_candidate("ZZCAT", "Zzz Catalog")
    active_ = _make_candidate("AAACT", "Aaa Active")
    repo.bulk_upsert_catalog([(inactive, "curated", [])])
    repo.bulk_upsert_catalog([(active_, "curated", [])])
    repo.set_catalog_active_tier("AAACT", "warm")

    results = repo.search_catalog("", verified_only=True, limit=10)
    symbols = [r["symbol"] for r in results]
    assert symbols.index("AAACT") < symbols.index("ZZCAT")


# ---------------------------------------------------------------------------
# list_index_codes_with_counts
# ---------------------------------------------------------------------------

def test_list_indices_returns_codes_with_counts(repo):
    for sym, idx in [("A", "FTSE_MIB"), ("B", "FTSE_MIB"), ("C", "SP500")]:
        cand = _make_candidate(sym)
        repo.bulk_upsert_catalog([(cand, "curated", [idx])])

    codes = repo.list_index_codes_with_counts()
    code_map = {c["code"]: c["count"] for c in codes}
    assert code_map["FTSE_MIB"] == 2
    assert code_map["SP500"] == 1


def test_list_indices_ordered_by_count_desc(repo):
    for sym, idx in [("A", "SP500"), ("B", "SP500"), ("C", "SP500"), ("D", "DAX")]:
        cand = _make_candidate(sym)
        repo.bulk_upsert_catalog([(cand, "curated", [idx])])

    codes = repo.list_index_codes_with_counts()
    counts = [c["count"] for c in codes]
    assert counts == sorted(counts, reverse=True)


def test_list_indices_empty_when_no_memberships(repo):
    cand = _make_candidate("LONE", "No Index")
    repo.bulk_upsert_catalog([(cand, "curated", [])])

    codes = repo.list_index_codes_with_counts()
    assert len(codes) == 0


# ---------------------------------------------------------------------------
# HTTP endpoint via TestClient
# ---------------------------------------------------------------------------

def test_search_endpoint_returns_200(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "ep.db"))
    get_settings.cache_clear()
    try:
        from fastapi.testclient import TestClient
        from investapp.app import create_app
        client = TestClient(create_app())
        resp = client.get("/api/universe/search?q=&limit=5")
        assert resp.status_code == 200
        data = resp.json()
        assert "total" in data
        assert "results" in data
    finally:
        get_settings.cache_clear()


def test_indices_endpoint_returns_list(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "ep2.db"))
    get_settings.cache_clear()
    try:
        from fastapi.testclient import TestClient
        from investapp.app import create_app
        client = TestClient(create_app())
        resp = client.get("/api/universe/indices")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, dict)
        assert "total" in data
        assert "groups" in data
        assert isinstance(data["groups"], list)
        # Each group has a label and a chips list
        for group in data["groups"]:
            assert "label" in group
            assert "chips" in group
    finally:
        get_settings.cache_clear()


def test_search_endpoint_index_param_filters(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "ep3.db"))
    get_settings.cache_clear()
    try:
        from fastapi.testclient import TestClient
        from investapp.app import create_app
        init_db()
        repo = AppRepository()
        cand = _make_candidate("ENEL.MI", "Enel")
        repo.bulk_upsert_catalog([(cand, "curated", ["FTSE_MIB"])])

        client = TestClient(create_app())
        resp = client.get("/api/universe/search?index=FTSE_MIB&limit=50")
        assert resp.status_code == 200
        symbols = [r["symbol"] for r in resp.json()["results"]]
        assert "ENEL.MI" in symbols
    finally:
        get_settings.cache_clear()


def test_search_endpoint_verified_only_default(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "ep4.db"))
    get_settings.cache_clear()
    try:
        from fastapi.testclient import TestClient
        from investapp.app import create_app
        init_db()
        repo = AppRepository()
        unverified = _make_candidate("UNWEB", "Unverified Web")
        repo.bulk_upsert_catalog([(unverified, "wikipedia", [])])

        client = TestClient(create_app())
        resp = client.get("/api/universe/search?q=UNWEB&limit=10")
        assert resp.status_code == 200
        symbols = [r["symbol"] for r in resp.json()["results"]]
        assert "UNWEB" not in symbols
    finally:
        get_settings.cache_clear()
