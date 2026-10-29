"""Tests for the asset_catalog table and AppRepository catalog methods."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import AssetCandidate, RiskTolerance
from investapp.storage import AppRepository, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _make_candidate(
    symbol: str = "TEST",
    name: str = "Test Asset",
    asset_type: str = "etf",
    regions: list[str] | None = None,
    sectors: list[str] | None = None,
    isin: str | None = None,
) -> AssetCandidate:
    return AssetCandidate(
        asset_id=symbol.lower().replace(".", "-"),
        symbol=symbol,
        name=name,
        asset_type=asset_type,
        regions=regions or ["Europe"],
        sectors=sectors or ["technology"],
        risk_level=RiskTolerance.balanced,
        notes="",
        isin=isin,
        data_source="catalog",
    )


@pytest.mark.parametrize(
    "source, expected_quality, expected_active, expected_tier_set",
    [
        ("curated", "verified", 1, True),
        ("wikipedia", "unverified", 0, False),
    ],
)
def test_bulk_upsert_inserts_with_quality_per_source(
    repo, source, expected_quality, expected_active, expected_tier_set
):
    cand = _make_candidate("XYZ", "Some Corp", "stock")
    count = repo.bulk_upsert_catalog([(cand, source, ["SP500"])])
    assert count == 1

    row = repo.get_catalog_entry("XYZ")
    assert row is not None
    assert row["data_quality"] == expected_quality
    assert row["active"] == expected_active
    if expected_tier_set:
        assert row["tier"] == "hot"
        assert row["verified_at"] is not None
    else:
        assert row["verified_at"] is None


def test_bulk_upsert_is_idempotent_and_preserves_curated_over_wikipedia(repo):
    cand = _make_candidate("MSFT", "Microsoft Corporation", "stock")
    repo.bulk_upsert_catalog([(cand, "curated", ["SP500"])])
    repo.bulk_upsert_catalog([(cand, "curated", ["SP500"])])

    _, active = repo.catalog_size()
    assert active == 1

    cand_wiki = _make_candidate("MSFT", "MSFT wiki name", "stock")
    repo.bulk_upsert_catalog([(cand_wiki, "wikipedia", [])])

    row = repo.get_catalog_entry("MSFT")
    assert row["name"] == "Microsoft Corporation"
    assert row["source"] == "curated"


def test_bulk_upsert_inserts_index_memberships(repo):
    cand = _make_candidate("ENI.MI", "Eni SpA", "stock", ["Italy"])
    repo.bulk_upsert_catalog([(cand, "curated", ["FTSE_MIB"])])

    codes = repo.list_index_codes_with_counts()
    assert any(c["code"] == "FTSE_MIB" for c in codes)


@pytest.mark.parametrize(
    "query, expected_symbol",
    [
        ("AMZN", "AMZN"),
        ("amazon", "AMZN"),
        ("US0231351067", "AMZN"),
    ],
)
def test_search_catalog_matches_symbol_name_or_isin(repo, query, expected_symbol):
    cand = _make_candidate("AMZN", "Amazon.com Inc.", "stock", isin="US0231351067")
    repo.bulk_upsert_catalog([(cand, "curated", ["SP500"])])

    results = repo.search_catalog(query)
    assert len(results) == 1
    assert results[0]["symbol"] == expected_symbol


def test_search_catalog_verified_only_hides_unverified(repo):
    cand = _make_candidate("WIKI1", "Wikipedia Corp", "stock")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    assert repo.search_catalog("WIKI1", verified_only=True) == []
    assert len(repo.search_catalog("WIKI1", verified_only=False)) == 1


def test_search_catalog_by_index_code_and_returns_memberships(repo):
    eni = _make_candidate("ENI.MI", "Eni SpA", "stock", ["Italy"])
    apple = _make_candidate("AAPL", "Apple Inc.", "stock", ["United States"])
    ucg = _make_candidate("UCG.MI", "UniCredit SpA", "stock")
    repo.bulk_upsert_catalog([
        (eni, "curated", ["FTSE_MIB"]),
        (apple, "curated", ["SP500"]),
        (ucg, "curated", ["FTSE_MIB", "EU_BLUE_CHIP"]),
    ])

    results = repo.search_catalog("", index_code="FTSE_MIB")
    symbols = {r["symbol"] for r in results}
    assert "ENI.MI" in symbols
    assert "UCG.MI" in symbols
    assert "AAPL" not in symbols

    ucg_results = repo.search_catalog("UCG")
    assert len(ucg_results) == 1
    memberships = set(ucg_results[0]["index_memberships"])
    assert {"FTSE_MIB", "EU_BLUE_CHIP"} <= memberships


def test_search_catalog_by_sector_filter(repo):
    nvda = _make_candidate("NVDA", "Nvidia Corp", "stock", sectors=["technology", "semiconductors"])
    jpm = _make_candidate("JPM", "JPMorgan Chase", "stock", sectors=["financials"])
    msft = _make_candidate("MSFT", "Microsoft", "stock", sectors=["technology"])
    repo.bulk_upsert_catalog([
        (nvda, "curated", []),
        (jpm, "curated", []),
        (msft, "curated", []),
    ])

    tech = {r["symbol"] for r in repo.search_catalog("", sector="technology")}
    assert tech == {"NVDA", "MSFT"}

    semis = {r["symbol"] for r in repo.search_catalog("", sector="semiconductors")}
    assert semis == {"NVDA"}

    # Sector composes additively with other filters.
    combo = repo.search_catalog("", sector="technology", asset_type="stock")
    assert {r["symbol"] for r in combo} == {"NVDA", "MSFT"}


def test_catalog_tag_spelling_is_exact_and_case_insensitive(repo):
    """D3-1: exact element match over the JSON lists, returning the catalog's spelling."""
    from investapp.storage import get_connection

    icln = _make_candidate("ICLN", "Clean Energy ETF", regions=["Global"], sectors=["clean-energy"])
    xom = _make_candidate("XOM", "Exxon", "stock", regions=["United States"], sectors=["Energy"])
    dead = _make_candidate("DEAD", "Gone", "stock", regions=["Frontier"], sectors=["mining"])
    repo.bulk_upsert_catalog([(icln, "curated", []), (xom, "wikipedia", []), (dead, "wikipedia", [])])
    with get_connection() as conn:
        conn.execute("UPDATE asset_catalog SET data_quality = 'dead' WHERE symbol = 'DEAD'")

    assert repo.catalog_tag_spelling("sector", "energy") == "Energy"   # not "clean-energy"
    assert repo.catalog_tag_spelling("sector", " CLEAN-energy ") == "clean-energy"
    assert repo.catalog_tag_spelling("region", "united states") == "United States"
    assert repo.catalog_tag_spelling("region", "United") is None        # no substring match
    assert repo.catalog_tag_spelling("sector", "mining") is None        # dead rows don't count
    assert repo.catalog_tag_spelling("region", "Frontier") is None


def test_list_index_codes_with_counts(repo):
    for sym, name, code in [
        ("ENI.MI", "Eni", "FTSE_MIB"),
        ("UCG.MI", "UniCredit", "FTSE_MIB"),
        ("AAPL", "Apple", "SP500"),
    ]:
        cand = _make_candidate(sym, name, "stock")
        repo.bulk_upsert_catalog([(cand, "curated", [code])])

    counts = repo.list_index_codes_with_counts()
    code_map = {c["code"]: c["count"] for c in counts}
    assert code_map["FTSE_MIB"] == 2
    assert code_map["SP500"] == 1


def test_mark_catalog_verified(repo):
    cand = _make_candidate("UNVERIFIED", "Unverified Corp", "stock")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])
    assert repo.get_catalog_entry("UNVERIFIED")["verified_at"] is None

    repo.mark_catalog_verified("UNVERIFIED")

    row = repo.get_catalog_entry("UNVERIFIED")
    assert row["verified_at"] is not None
    assert row["data_quality"] == "verified"


def test_mark_catalog_viewed(repo):
    cand = _make_candidate("VIEWED", "Viewed Corp", "stock")
    repo.bulk_upsert_catalog([(cand, "curated", [])])
    assert repo.get_catalog_entry("VIEWED")["last_viewed_at"] is None

    repo.mark_catalog_viewed("VIEWED")
    assert repo.get_catalog_entry("VIEWED")["last_viewed_at"] is not None


def test_load_full_and_active_catalog_filter_by_verified_and_active(repo):
    cand1 = _make_candidate("C1", "Curated One", "etf")
    cand2 = _make_candidate("C2", "Wikipedia One", "stock")
    repo.bulk_upsert_catalog([(cand1, "curated", []), (cand2, "wikipedia", [])])

    full_symbols = {c.symbol for c in repo.load_full_catalog()}
    assert "C1" in full_symbols
    assert "C2" not in full_symbols  # unverified excluded from load_full_catalog

    active_symbols = {c.symbol for c in repo.load_active_catalog()}
    assert "C1" in active_symbols
    assert "C2" not in active_symbols  # active=0 excluded


def test_load_active_catalog_filter_by_tier(repo):
    hot = _make_candidate("HOT", "Hot Asset", "etf")
    cold_cand = _make_candidate("COLD", "Cold Asset", "etf")
    repo.bulk_upsert_catalog([(hot, "curated", []), (cold_cand, "curated", [])])
    repo.set_catalog_active_tier("COLD", "cold")

    hot_list = repo.load_active_catalog(tier="hot")
    assert any(c.symbol == "HOT" for c in hot_list)
    assert not any(c.symbol == "COLD" for c in hot_list)


def test_catalog_size(repo):
    cand1 = _make_candidate("X1", "One", "etf")
    cand2 = _make_candidate("X2", "Two", "stock")
    repo.bulk_upsert_catalog([(cand1, "curated", []), (cand2, "wikipedia", [])])

    verified, active = repo.catalog_size()
    assert verified == 1
    assert active == 1
