"""US ETFs that brokers may not sell to private investors in the EU and UK (PRIIPs)."""

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.services.monitoring_board import MonitoringBoardService
from investapp.services.platforms import is_us_fund, not_sold_to
from investapp.services.profile import ProfileService
from investapp.services.runtime import MonitoringWorkflow
from investapp.services.universe_loader import load_universe
from investapp.storage import AppRepository


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "sold.db"))
    get_settings.cache_clear()
    client = TestClient(create_app())
    MonitoringWorkflow().prepare_first_start()
    return client


def _rank(country: str, watch: str | None = None) -> dict:
    repo = AppRepository()
    repo.save_profile(ProfileService().default_profile().model_copy(update={
        "country": country, "preferred_regions": ["United States", "Europe"], "preferred_sectors": ["technology"]}))
    if watch:
        repo.add_to_watchlist("default", watch, "Watched")
    MonitoringWorkflow().run_monitoring_cycle()
    return {r.candidate.symbol: r for r in repo.get_latest_snapshot().recommendations}


@pytest.mark.parametrize("country, blocked", [
    ("Italy", True), (" italia ", True), ("DE", True), ("United Kingdom", True), ("Österreich", True),
    ("Switzerland", False), ("United States", False), ("", False), ("Atlantis", False)])
def test_country_decides(country, blocked) -> None:
    assert _not_sold(country, []) is blocked


@pytest.mark.parametrize("country, platforms, blocked", [
    ("Switzerland", ["trade_republic"], True),
    ("Switzerland", ["trade_republic", "fineco"], True),
    ("Switzerland", ["trade_republic", "interactive_brokers"], False),  # one of them can sell it
    ("United States", ["interactive_brokers"], False),
    ("Italy", ["interactive_brokers"], True)])  # it follows the rule for EU residents
def test_platforms_decide_outside_the_eu(country, platforms, blocked) -> None:
    assert _not_sold(country, platforms) is blocked


def _not_sold(country: str, platforms: list[str]) -> bool:
    profile = ProfileService().default_profile().model_copy(
        update={"country": country, "trading_platforms": platforms})
    return not_sold_to(profile, "SPY.US", None, ["etf"])


def test_which_assets_are_us_etfs() -> None:
    assert is_us_fund("VUG", None, ["etf"])
    assert is_us_fund("TIPS", None, ["bond", "etf"])
    assert not is_us_fund("AAPL.US", None, ["stock"])
    assert not is_us_fund("VWCE", "IE00BK5BQT80", ["etf"])
    assert not is_us_fund("0P0000GAN1", None, ["fund"])


def test_the_lists_split_cleanly() -> None:
    us = [a for a in load_universe() if is_us_fund(a.symbol, a.isin, a.asset_categories)]
    assert len(us) > 140
    assert not [a.symbol for a in us if "UCITS" in a.name]


def test_ranking_leaves_them_out_for_an_eu_resident_only(client) -> None:
    eu = _rank("Italy")
    assert "EQQQ.L" in eu and "QQQ.US" not in eu and "VUG" not in eu
    assert any(s.endswith(".US") for s in eu)  # US shares are sold in the EU
    assert "QQQ.US" in _rank("United States")


def test_a_watched_one_stays_and_is_marked(client) -> None:
    ranked = _rank("Italy", watch="QQQ.US")
    assert list(ranked)[-1] == "QQQ.US"  # a perfect match, but never a top pick
    board = MonitoringBoardService().build_board_from_snapshot(AppRepository().get_latest_snapshot())
    assert board.overall[-1].recommendation.candidate.symbol == "QQQ.US"
    rec = ranked["QQQ.US"]
    assert rec.platform_availability.status == "restricted"
    assert rec.candidate.sectors == ["technology"]  # not the generic "diversified"
    assert "Not sold in EU" in client.get("/").text


def test_search_marks_them(client) -> None:
    def row():
        rows = client.get("/api/universe/search?q=QQQ.US").json()["results"]
        return next(r for r in rows if r["symbol"] == "QQQ.US")

    assert row()["not_sold"] is False  # no profile, no country
    _rank("Italy")
    assert row()["not_sold"] is True


def test_us_mutual_funds_are_not_sold_either() -> None:
    assert is_us_fund("VDIGX", None, ["fund"]) and is_us_fund("VDIGX.US", None, ["fund"])
    assert not is_us_fund("0P0000U65Z.F", None, ["fund"]) and not is_us_fund("AAPL.US", None, ["stock"])
    assert not is_us_fund("ABCDX", "LU0123456789", ["fund"])
