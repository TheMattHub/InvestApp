"""The assistant and practice portfolios: one level for everything, trades only through the trading
rules, and no figure of the person's in what a cloud AI reads. Fake market, fake AI."""
import json

import pytest
from fastapi.testclient import TestClient
from test_trading_engine import LIMITS, PASSWORD, _account, eng, market  # noqa: F401

from investapp.app import create_app
from investapp.models import AssetCandidate
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import commands, tools
from investapp.services.assistant import service as service_module
from investapp.services.assistant.changes import ChangeLog
from investapp.services.assistant.masking import Vault
from investapp.services.assistant.service import AssistantService
from investapp.services.trading import controls
from investapp.storage import AppRepository

ASSETS = [AssetCandidate(asset_id=s.lower(), symbol=s, name=n, asset_type="stock", regions=["Europe"], sectors=["energy"],
                         risk_level="growth", notes="", isin="DE" + s, price_currency="EUR")
          for s, n in (("AAA.DE", "Alpha AG"), ("BBB.DE", "Beta SE"))]


@pytest.fixture()
def box(eng, monkeypatch):  # noqa: F811
    for module in (service_module, tools):
        monkeypatch.setattr(module, "load_catalog", lambda: ASSETS)

    def make(outside_text=False, spoken=False, share=False):
        return tools.ToolBox(AppRepository(), Vault(), share, outside_text, spoken)
    return make


def _trade(toolbox, **args):
    portfolio = json.loads(toolbox.run("get_practice", {}))["portfolios"][0]["id"]
    return toolbox.run("request_trade", {"portfolio": portfolio, "symbol": "AAA.DE", "side": "buy", "size": "2%",
                                         "reason": "It fits"} | args)


def test_a_trade_goes_through_the_rules_and_a_repeat_never_trades_twice(eng, box):  # noqa: F811
    toolbox = box()
    assert _trade(toolbox).startswith("filled")
    assert _trade(toolbox).startswith("filled")
    (reply,) = toolbox.replies
    assert "pretend money" in reply.text and "Alpha AG (AAA.DE, DEAAA.DE)" in reply.text and reply.open == "trading"
    assert len([o for o in eng.state()["orders"] if o["status"] == "filled"]) == 1
    assert _trade(box(), symbol="BBB.DE", size="100%").startswith("waiting")
    again = box()
    assert _trade(again).startswith("refused")  # asked again in a new message
    assert "Not done." in again.replies[0].text  # said by the app, not left to the AI


@pytest.mark.parametrize("why", [{"spoken": True}, {"outside_text": True}])
def test_spoken_or_after_outside_text_waits_at_every_level(eng, box, why):  # noqa: F811
    toolbox = box(**why)
    assert eng.controls().level == 5 and _trade(toolbox).startswith("waiting")
    assert "waits for your yes" in toolbox.replies[0].text
    (order,) = eng.state()["waiting"]
    assert eng.approve(order["order_id"], order["fingerprint"])["status"] == "filled"


def test_amounts_are_filled_in_here_and_never_told(box):
    toolbox = box()
    toolbox._vault.mask("put 55 euros in alpha")
    answer = _trade(toolbox, size="[N1]", reason="They asked for [N1]")
    assert answer.startswith("filled") and "55" not in answer
    assert "55 in the portfolio's currency" in toolbox.replies[0].text
    assert "ask the person" in _trade(toolbox, symbol="BBB.DE", size="1.250")
    for bad in ({"size": "a lot"}, {"side": "short"}, {"symbol": "NOPE"}, {"portfolio": "x"}):
        assert _trade(toolbox, **bad).startswith("error"), bad


def test_an_overview_holds_percentages_only(eng, box):  # noqa: F811
    _trade(box())
    text = box().run("get_practice", {})
    found = json.loads(text)
    assert found["trading"] == "on" and found["portfolios"][0]["holdings"]["AAA.DE"]["weight"].endswith("%")
    assert "5000" not in text


def test_a_copy_of_the_real_holdings_stays_here_unless_shared(box, monkeypatch):
    real = tools.agent.portfolio_overview
    monkeypatch.setattr(tools.agent, "portfolio_overview", lambda p: real(p) | {"copy_of_real_holdings": True})
    assert "not shared" in box().run("get_practice", {}) and "cash" not in box().run("get_practice", {})
    assert "cash" in box(share=True).run("get_practice", {})


def test_trades_per_message_are_limited(box):
    toolbox = box()
    for n in range(1, tools.MAX_TRADES + 1):
        _trade(toolbox, size=f"{n}%")
    assert "at most" in _trade(toolbox, size="9%")


def test_pausing_works_in_words_and_starting_again_does_not(eng, box):  # noqa: F811
    assert "Done" in box().run("request_change", {"command": "pause trading"})
    assert eng.controls().paused and _trade(box()).startswith("refused")
    assert commands.parse("stop all trading now").kind == "pause_trading"
    reply = AssistantService(AppRepository()).handle("resume trading")
    assert eng.controls().paused and not reply.done


def test_the_level_decides_whether_records_change_at_once(eng):  # noqa: F811
    repo = AppRepository()
    log = ChangeLog(repo)
    for level, mode in ((1, "ask"), (2, "ask"), (3, "full"), (5, "full")):
        controls.change({**LIMITS, "level": level}, PASSWORD)
        assert log.mode() == mode, level


def test_do_it_at_once_is_not_carried_over_silently(eng):  # noqa: F811
    controls.change({"level": 2}, None)
    AppSettingsService(AppRepository()).save({"assistant_mode": "full"})
    client = TestClient(create_app())
    state = client.get("/api/assistant/").json()
    assert state["level"] == 2 and state["had_full_mode"]
    client.delete("/api/assistant/old-mode")
    state = client.get("/api/assistant/").json()
    assert state["level"] == 2 and not state["had_full_mode"]
