"""Leaving out sectors and topics, and saying what can't be checked."""
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.models import AssetCandidate
from investapp.services import exclusions
from investapp.services.assistant import checkup
from investapp.services.assistant.service import AssistantService
from investapp.services.profile import ProfileService
from investapp.services.providers import ScreeningEngine
from investapp.services.recommendations import RecommendationService
from investapp.storage import AppRepository, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    init_db()
    return AppRepository()


def profile(*left_out, **more):
    return ProfileService().default_profile().model_copy(
        update={"excluded_sectors": list(left_out), "preferred_assets": ["stock", "etf"], **more})


def stock(symbol, sector="consumer"):
    return AssetCandidate(asset_id=symbol.lower(), symbol=symbol, name=symbol, asset_type="stock",
                          regions=["Global"], sectors=[sector], risk_level="balanced", notes="")


INDUSTRIES = {
    "PM.US": "Tobacco", "RHM.DE": "Aerospace & Defense", "LVS.US": "Resorts & Casinos",
    "HEIA.AS": "Beverages—Brewers", "RI.PA": "Beverages - Wineries & Distilleries", "BP.L": "Oil & Gas Integrated",
    "1088.HK": "Thermal Coal", "KO.US": "Beverages—Non-Alcoholic", "PG.US": "Household & Personal Products",
}


@pytest.mark.parametrize("word,symbols", [
    ("Tobacco", {"PM.US"}), ("arms", {"RHM.DE"}), ("Defence", {"RHM.DE"}), ("gambling", {"LVS.US"}),
    ("alcohol", {"HEIA.AS", "RI.PA"}), ("fossil-fuels", {"BP.L", "1088.HK"}), ("palm oil", set()),
])
def test_a_topic_finds_its_companies(repo, word, symbols):
    repo.save_industries(INDUSTRIES)
    assert {s for s in INDUSTRIES if exclusions.matches(profile(word), stock(s))} == symbols


def test_sectors_match_however_they_are_written(repo):
    assert exclusions.matches(profile("Real Estate"), stock("X", "real-estate")) == ["Real Estate"]
    assert exclusions.matches(profile("energy"), stock("X", "consumer")) == []


def test_what_is_left_out_never_comes_back_when_nothing_else_fits(repo):
    repo.save_industries(INDUSTRIES)
    engine = ScreeningEngine()
    assert engine._screen_candidates([stock("PM.US")], profile("tobacco")) == []
    assert engine._screen_candidates([stock("PM.US")], profile("palm oil")) != []


def test_a_followed_share_that_is_left_out_loses_points(repo):
    repo.save_industries(INDUSTRIES)

    def result(p):
        return RecommendationService().build_recommendations(
            p, ProfileService().summarize_fit(p), [stock("PM.US")], limit=None)

    before, after = result(profile()), result(profile("tobacco"))
    assert before and (not after or after[0].match_score < before[0].match_score)


def test_industries_are_looked_up_only_for_a_topic_and_only_once(repo, monkeypatch):
    asked = []
    monkeypatch.setattr(exclusions, "_to_check", lambda repo: ["PM.US", "KO.US", "NEW"])
    monkeypatch.setattr(exclusions, "_fetch_industry",
                        lambda s: asked.append(s) or {"PM.US": "Tobacco", "KO.US": "Beverages"}.get(s, ""))
    repo.save_profile(profile("energy"))
    assert exclusions.refresh(repo) == 0
    repo.save_profile(profile("tobacco"))
    assert exclusions.unchecked(repo, profile("tobacco")) == 3
    assert exclusions.refresh(repo) == 3 and exclusions.refresh(repo) == 0
    assert sorted(asked) == ["KO.US", "NEW", "PM.US"]
    assert exclusions.unchecked(repo, profile("tobacco")) == 1
    assert exclusions.unchecked(repo, profile("energy")) == 0
    assert exclusions.matches(profile("tobacco"), stock("PM.US"))


def test_an_outage_stores_nothing_and_stops(repo, monkeypatch):
    asked = []
    monkeypatch.setattr(exclusions, "_to_check", lambda repo: [f"S{i}" for i in range(200)])
    monkeypatch.setattr(exclusions, "_fetch_industry", lambda s: asked.append(s))
    repo.save_profile(profile("tobacco"))
    assert exclusions.refresh(repo) == 0
    assert len(asked) <= 40 and repo.get_industries() == {}


def test_the_assistant_takes_topics_and_says_what_they_miss(repo):
    repo.save_profile(profile())
    reply = AssistantService(repo).handle("avoid defence stocks")
    assert reply.change_set and "Funds are not checked" in reply.text
    AssistantService(repo).log.apply(reply.change_set.set_id)
    assert repo.get_profile()[0].excluded_sectors == ["weapons"]
    assert "already" in AssistantService(repo).handle("no weapons").text
    refused = AssistantService(repo).handle("avoid palm oil")
    assert refused.change_set is None and "can't leave that out" in refused.text


def test_the_app_says_what_it_cannot_check(repo):
    repo.save_profile(profile("palm oil", "tobacco"))
    findings = checkup.check(repo)
    assert any("palm oil" in f.detail and "tobacco" not in f.detail for f in findings)
    with TestClient(create_app()) as client:
        page = client.get("/").text
        assert "Nothing is left out for palm oil" in page and "Funds are not checked" in page
        assert "shares could not be checked" in page
