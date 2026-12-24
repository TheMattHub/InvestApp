"""AI prices: read from Anthropic's page, checked, and never able to loosen the budget cap by mistake."""
from pathlib import Path
from types import SimpleNamespace as NS

import httpx
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import AiRequest
from investapp.services import ai_budget, ai_prices
from investapp.services.ai_budget import AiBudget, BudgetExceeded, cost_usd
from investapp.services.ai_client import AiClient
from investapp.services.ai_prices import BUILT_IN, PriceBook, PricePageError, find_price, parse
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository, init_db

PAGE = (Path(__file__).parent / "fixtures/ai_prices/pricing.md").read_text(encoding="utf-8")
ROW = "| Claude Sonnet 5.6 | $2 / MTok | $2.50 / MTok | $4 / MTok | $0.10 / MTok<sup>2</sup> | $10 / MTok |"
NEW = "| Claude Sonnet 6 | $3 / MTok | $3.75 / MTok | $6 / MTok | $0.15 / MTok | $15 / MTok |"


@pytest.fixture()
def repo(monkeypatch, tmp_path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "prices.db"))
    get_settings.cache_clear()
    init_db()
    ai_budget._reservations.clear()
    yield AppRepository()
    ai_budget._reservations.clear()
    get_settings.cache_clear()


def _refresh(repo, page=PAGE, status=200) -> list[httpx.Request]:
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(status, text=page)
    PriceBook(repo).refresh(httpx.MockTransport(answer))
    return seen


def _client(repo, fake=None, **settings) -> AiClient:
    repo.save_settings({"ai_provider": "anthropic", "anthropic_api_key": "sk-test", **settings})
    svc = AppSettingsService(repo)
    return AiClient(repo, svc, AiBudget(repo, svc), anthropic_factory=lambda key: fake)


def _req(**kw) -> AiRequest:
    return AiRequest(tier=2, job_type="test", system="s", prompt="p", max_output_tokens=1000, **kw)


def test_the_recorded_page_holds_every_built_in_price():
    prices, wrong = parse(PAGE)
    assert wrong == [] and {m: prices[m] for m in BUILT_IN} == BUILT_IN
    assert prices["claude-opus-4-1"].retired and not prices["claude-mythos-5-2"].retired


def test_long_prompts_and_dated_names():
    assert cost_usd("claude-haiku-5-5", 100_000, 0) == pytest.approx(0.01)
    assert cost_usd("claude-haiku-5-5", 1, 0, cache_read_tokens=100_000) == pytest.approx(0.0050005)
    assert find_price(BUILT_IN, "claude-sonnet-5-6-20261201") == BUILT_IN["claude-sonnet-5-6"]
    assert find_price(BUILT_IN, "claude-sonnet-5-7") is None


def test_a_new_model_and_a_changed_price_are_used(repo):
    client = _client(repo, ai_model_default="claude-sonnet-6")
    at_highest = client.estimate_cost(_req(), 1000)
    seen = _refresh(repo, PAGE.replace(ROW, ROW.replace("$10 ", "$12 ") + "\n" + NEW))
    assert [str(r.url) for r in seen] == [ai_prices.PRICES_URL] and not seen[0].content
    assert at_highest == pytest.approx(0.06)
    assert _client(repo).estimate_cost(_req(), 1000) == pytest.approx(0.018)
    assert _client(repo, ai_model_default="claude-sonnet-5-6").estimate_cost(_req(), 1000) == pytest.approx(0.014)


@pytest.mark.parametrize("row", [
    ROW.replace("$2 /", "$0.02 /").replace("$10 /", "$0.10 /"),  # a hundredth of the known price
    ROW.replace("$10 /", "$1000 /"),
    ROW.replace("$10 /", "$1 /"),  # output cheaper than input
])
def test_a_price_that_looks_wrong_is_not_used(repo, row):
    _refresh(repo, PAGE.replace(ROW, row))
    book = PriceBook(repo)
    assert book.prices()["claude-sonnet-5-6"] == BUILT_IN["claude-sonnet-5-6"]
    shown = book.overview({"default": "claude-sonnet-5-6"})["chosen"]["default"]
    assert (shown["looks_wrong"], shown["source"], shown["output"]) == (True, "built_in", 10.0)


def test_an_unbelievable_new_model_counts_at_the_highest_price(repo):
    _refresh(repo, PAGE.replace(ROW, ROW + "\n" + NEW.replace("$15 ", "$0.15 ")))
    shown = PriceBook(repo).overview({"default": "claude-sonnet-6"})["chosen"]["default"]
    assert (shown["source"], shown["input"], shown["output"]) == ("highest", 10.0, 50.0)


def test_two_rows_for_one_model_count_at_the_dearer():
    prices, _ = parse(PAGE.replace(ROW, ROW + "\n" + ROW.replace("5.6 |", "5.6 (from March) |").replace("$10 ", "$14 ")))
    assert prices["claude-sonnet-5-6"].output == 14.0


@pytest.mark.parametrize("page", [
    "", "<html>Sorry</html>", PAGE.replace("Output tokens", "Something else"),
    PAGE.replace(" / MTok", " / token"), PAGE.replace("$", "€"),
])
def test_a_page_that_is_no_price_list_is_refused(page):
    with pytest.raises(PricePageError):
        parse(page)


@pytest.mark.parametrize(("page", "status"), [("nothing", 200), ("", 503)])
def test_a_failed_check_keeps_the_last_prices_and_says_so(repo, page, status):
    _refresh(repo, PAGE.replace(ROW, ROW + "\n" + NEW))
    before = PriceBook(repo).overview({"default": "claude-sonnet-6"})
    _refresh(repo, page, status)
    after = PriceBook(repo).overview({"default": "claude-sonnet-6"})
    assert after["problem"] and not before["problem"]
    assert (after["chosen"], after["checked_at"]) == (before["chosen"], before["checked_at"])


def test_a_damaged_store_falls_back_to_the_built_in_prices(repo):
    repo.save_settings({"ai_price_list": '{"prices": {"claude-x": 1}}'})
    assert PriceBook(repo).prices() == BUILT_IN


def test_the_cap_still_refuses_a_model_without_a_price(repo):
    # $0.015 would do at Sonnet's price; at the highest known one it does not fit.
    client = _client(repo, ai_model_default="claude-unknown-9", ai_monthly_budget_usd="0.03")
    with pytest.raises(BudgetExceeded):
        client.complete(_req(), 1000)


def test_a_declined_attempt_is_counted_with_the_answer(repo):
    def usage(**kw):
        return NS(input_tokens=1000, output_tokens=100, **kw)
    reply = NS(model="claude-sonnet-5-5", stop_reason="end_turn", content=[NS(type="text", text="ok")], usage=usage(
        iterations=[usage(type="message", model="claude-sonnet-5-6"),
                    usage(type="fallback_message", model="claude-sonnet-5-5")]))
    fake = NS(beta=NS(messages=NS(create=lambda **kw: reply)))
    assert _client(repo, fake).complete(_req(), 1000).cost_usd == pytest.approx(0.006)
    reply.usage = usage(iterations=[usage(type="message", model="claude-sonnet-5-5")])
    assert _client(repo, fake).complete(_req(), 1000).cost_usd == pytest.approx(0.003)


def test_the_settings_page_checks_prices_only_for_claude(repo, monkeypatch):
    checks = []
    monkeypatch.setattr(PriceBook, "refresh", lambda self: checks.append(1))
    api = TestClient(create_app())
    assert api.post("/api/ai/prices").status_code == 200
    ai_prices.run_daily()
    assert checks == []
    repo.save_settings({"ai_provider": "anthropic", "ai_model_thorough": "claude-opus-5-6"})
    found = api.post("/api/ai/prices").json()
    ai_prices.run_daily()
    assert checks == [1, 1]
    assert found["chosen"]["thorough"]["output"] == 20.0 and "claude-sonnet-5-6" in found["models"]
    assert api.get("/api/ai/prices").json() == found and checks == [1, 1]
