"""Practice portfolios: by hand, by the AI, or both, with a record of who did what."""
import json

import pytest
from fastapi.testclient import TestClient
from test_trading_engine import LIMITS, PASSWORD, eng, market  # noqa: F401 (fixtures)

from investapp.app import create_app
from investapp.models import AssetCandidate, Recommendation
from investapp.services import ai_budget, market_context, practice_ai
from investapp.services.ai_budget import AiBudget
from investapp.services.ai_client import AiClient
from investapp.services.analysis import slot
from investapp.services.app_settings import AppSettingsService
from investapp.services.trading import agent, controls, ledger, practice
from investapp.services.trading.engine import ApprovalError
from investapp.storage import AppRepository, get_connection

INDEX = practice.INDEX_SYMBOL


@pytest.fixture()
def e(eng, market):  # noqa: F811
    market.prices[INDEX] = 100.0
    return eng


def _new(e, name="Second", run_by="me", cash=1000, copy=False, password=PASSWORD, goal=""):
    practice.create(e, name, goal, cash, copy, run_by, password)
    return next(p for p in practice.overview(e)["portfolios"] if p["name"] == name)["account_id"]


def _get(e, account_id):
    return practice.overview(e, account_id)["portfolios"][0]


def _hand(e, account_id, side="buy", symbol="AAA.DE", request_id="h1", **size):
    size = size or {"amount": 100}
    review = practice.trade(e, account_id, request_id, symbol, side, size, "", None)["review"]
    return practice.trade(e, account_id, request_id, symbol, side, {"quantity": review["quantity"]}, "my idea",
                          review["unit_value"])


# ── By hand ───────────────────────────────────────────────────────────

def test_a_review_trades_nothing_and_a_confirmed_trade_is_recorded_as_the_users(e):
    pid = _new(e)
    review = practice.trade(e, pid, "h1", "AAA.DE", "buy", {"amount": 100}, "", None)["review"]
    assert (review["quantity"], review["value"], review["fee"], review["asks"]) == (10, 100, 1, [])
    assert _get(e, pid)["trades"] == [] and _get(e, pid)["cash"] == 1000
    assert _hand(e, pid)["status"] == "filled"
    p = _get(e, pid)
    assert [(t["by"], t["symbol"], t["note"]) for t in p["trades"]] == [("user", "AAA.DE", "my idea")]
    assert p["cash"] == pytest.approx(1000 - 100.05 - 1)
    assert p["count"] == {"user": 1, "approved": 0, "assistant": 0}
    assert _hand(e, pid)["status"] == "filled" and len(_get(e, pid)["trades"]) == 1  # the same click twice
    assert e.state()["orders"] == []  # the Trading page lists the assistant's requests


def test_the_users_own_trades_ignore_what_binds_the_ai(e):
    pid = _new(e)
    e.lock_asset("AAA.DE")
    controls.change({"level": 1, "locked_cash": 1000}, None)
    e.pause("user", "x")
    assert _hand(e, pid)["status"] == "filled"


def test_doubts_are_shown_and_wrong_trades_refused(e, market):  # noqa: F811
    pid = _new(e)
    from datetime import timedelta
    market.age = timedelta(hours=20)
    market.prices["AAA.DE"] = 12.0
    review = practice.trade(e, pid, "h1", "AAA.DE", "buy", {"amount": 100}, "", None)["review"]
    assert len(review["asks"]) == 2 and "closed" in review["asks"][0] and "price moved" in review["asks"][1]
    for size, side, symbol, text in (
        ({"amount": 5000}, "buy", "AAA.DE", "free cash"), ({"quantity": 1}, "sell", "AAA.DE", "that many"),
        ({"amount": 10}, "buy", "NOPE", "exactly this symbol"), ({"amount": -1}, "buy", "AAA.DE", "not valid"),
        ({"amount": float("nan")}, "buy", "AAA.DE", "not valid"), ({"percent_of_budget": 5}, "buy", "AAA.DE", "not valid"),
        ({}, "buy", "AAA.DE", "one size"), ({"amount": 1}, "short", "AAA.DE", "buy or sell"),
    ):
        with pytest.raises(ApprovalError, match=text):
            practice.trade(e, pid, "x", symbol, side, size, "", 1.0)
    market.prices["AAA.DE"] = 30.0
    with pytest.raises(ApprovalError, match="does not fit"):
        practice.trade(e, pid, "x", "AAA.DE", "buy", {"amount": 10}, "", None)
    assert _get(e, pid)["trades"] == []


@pytest.mark.parametrize("seen", [9.0, 0.0, -10.0, float("nan")])
def test_a_price_that_moved_since_the_review_must_be_seen_again(e, seen):
    pid = _new(e)
    with pytest.raises(ApprovalError, match="price moved"):
        practice.trade(e, pid, "h1", "AAA.DE", "buy", {"quantity": 1}, "", seen)


def test_an_ai_portfolio_cannot_be_traded_by_hand_nor_a_users_one_by_the_ai(e):
    mine, robots = _new(e, "Mine"), _new(e, "Robot", "ai")
    with pytest.raises(ApprovalError, match="AI alone"):
        _hand(e, robots)
    assert agent.request_trade("a1", "AAA.DE", "buy", "x", amount=50, portfolio=mine)["code"] == "no_such_portfolio"
    assert agent.portfolio_overview(mine) is None
    with pytest.raises(LookupError):
        _hand(e, "sim-nope")


# ── Several side by side ──────────────────────────────────────────────

def test_limits_and_trades_of_one_portfolio_do_not_touch_another(e):
    first = e.controls().accounts[0]
    second = _new(e, "Robot", "ai", cash=5000)
    assert agent.request_trade("a0", "AAA.DE", "buy", "x", amount=200)["code"] == "which_portfolio"
    for pid in (first, second):  # the same trade is no repeat in another portfolio, and each has its own budget
        for n, symbol in enumerate(("AAA.DE", "BBB.DE")):
            r = agent.request_trade(f"{pid}{n}", symbol, "buy", "x", amount=290, portfolio=pid)
            assert (r["status"], r["portfolio"]) == ("filled", pid)
    assert agent.request_trade("a1", "CCC.DE", "buy", "x", amount=100, portfolio=second)["status"] == "waiting"
    assert [a["day_trades"] for a in e.state()["accounts"]] == [2, 2]
    assert agent.request_trade(f"{first}0", "AAA.DE", "buy", "x", amount=290, portfolio=second)["code"] == "request_id_reused"


def test_giving_the_ai_a_portfolio_needs_the_password_at_automatic_levels(e):
    with pytest.raises(controls.PasswordNeeded):
        _new(e, "Robot", "ai", password=None)
    assert len(practice.overview(e)["portfolios"]) == 1  # nothing half made
    with get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM sim_accounts").fetchone()["n"] == 1
    pid = _new(e, password=None)  # the user's own needs none
    with pytest.raises(controls.PasswordNeeded):
        practice.set_run_by(pid, "both", None)
    practice.set_run_by(pid, "both", PASSWORD)
    assert _get(e, pid)["run_by"] == "both"
    controls.change({"level": 2}, None)
    practice.set_run_by(pid, "me", None)
    practice.set_run_by(pid, "ai", None)  # every trade is confirmed anyway
    with pytest.raises(controls.PasswordNeeded):
        controls.change({"level": 5}, None)


def test_taking_a_portfolio_away_cancels_its_requests_and_giving_it_back_keeps_its_losses(e, market):  # noqa: F811
    first, second = e.controls().accounts[0], _new(e, "Robot", "ai", cash=5000)
    agent.request_trade("a1", "AAA.DE", "buy", "x", amount=300, portfolio=second)
    agent.request_trade("a2", "BBB.DE", "buy", "x", amount=400, portfolio=second)
    agent.request_trade("a3", "BBB.DE", "buy", "x", amount=400, portfolio=first)
    assert len(e.state()["waiting"]) == 2
    order = next(o for o in e.state()["waiting"] if o["portfolio"] == second)
    practice.set_run_by(second, "me", None)
    assert [o["portfolio"] for o in e.state()["waiting"]] == [first]
    with pytest.raises(ApprovalError):
        e.approve(order["order_id"], order["fingerprint"])
    practice.set_run_by(second, "ai", PASSWORD)
    market.prices["AAA.DE"] = 8.0
    e.check_now()
    assert e.controls().paused  # the loss from before still counts


def test_a_loss_in_one_portfolio_pauses_all_and_resuming_restarts_each_count(e, market):  # noqa: F811
    second = _new(e, "Robot", "ai", cash=5000)
    agent.request_trade("a1", "AAA.DE", "buy", "x", amount=300, portfolio=second)
    market.prices["AAA.DE"] = 7.5
    e.check_now()
    assert e.controls().paused
    with pytest.raises(controls.ControlError):
        controls.change({"paused": False}, PASSWORD, {second: None})
    controls.change({"paused": False}, PASSWORD, e.results_now())
    e.check_now()
    assert not e.controls().paused
    market.prices["AAA.DE"] = 5.5
    e.check_now()
    assert e.controls().paused


def test_closing_keeps_the_record_and_frees_the_name(e):
    pid = _new(e, "Robot", "ai")
    with pytest.raises(controls.ControlError, match="this name"):
        _new(e, "robot")
    agent.request_trade("a1", "AAA.DE", "buy", "x", amount=100, portfolio=pid)
    practice.close(pid)
    assert pid not in e.controls().accounts and practice.overview(e, pid)["portfolios"] == []
    assert _new(e, "Robot") != pid
    with pytest.raises(LookupError):
        practice.close(pid)
    assert any(x["data"].get("account_id") == pid for x in e.state()["log"])


def test_other_currency_is_refused_while_the_ai_has_a_portfolio(e):
    with pytest.raises(controls.ControlError, match="EUR"):
        controls.set_access("sim-usd", "USD", True, PASSWORD)
    practice.close(e.controls().accounts[0])
    c = controls.set_access("sim-usd", "USD", True, PASSWORD)
    assert (c.currency, c.level, c.budget) == ("USD", 3, 0)


# ── A copy of the real holdings ───────────────────────────────────────

def _hold(symbol, quantity):
    repo = AppRepository()
    entry = repo.add_to_watchlist("default", symbol, symbol, symbol.lower(), 10.0, "EUR")
    repo.save_holding_metadata(entry.entry_id, quantity, asset_type="stock")
    return repo


def test_a_copy_starts_at_todays_value_and_never_changes_the_real_holdings(e, market):  # noqa: F811
    _hold("AAA.DE", 7)
    repo = _hold("OWN", 3)
    before = repo.get_all_holding_metadata("default")
    left_out = practice.create(e, "Copy", "", 30, True, "both", PASSWORD)
    assert left_out == ["OWN"]
    pid = e.controls().accounts[-1]
    p = _get(e, pid)
    assert (p["value"], p["start_value"], p["result_pct"], p["copied"]) == (100, 100, 0, True)
    market.prices["AAA.DE"] = 11.0
    _hand(e, pid, amount=20)
    assert repo.get_all_holding_metadata("default") == before
    # The AI sells what is not its own only after asking.
    assert agent.request_trade("a1", "AAA.DE", "sell", "x", percent_of_position=100, portfolio=pid)["status"] == "waiting"


def test_nothing_to_start_with_is_refused(e, market):  # noqa: F811
    for cash, copy in ((0, False), (0, True), (-5, False), (float("nan"), False), (float("inf"), False)):
        with pytest.raises(controls.ControlError):
            _new(e, "X", cash=cash, copy=copy)
    with pytest.raises(controls.ControlError):
        _new(e, "  ")
    with pytest.raises(controls.ControlError):
        _new(e, "X", run_by="nobody")


# ── Results ───────────────────────────────────────────────────────────

def test_who_did_what_adds_up_to_the_whole_result(e, market):  # noqa: F811
    _hold("BBB.DE", 10)
    practice.create(e, "Copy", "", 1000, True, "both", PASSWORD)
    pid = e.controls().accounts[-1]
    _hand(e, pid, amount=100)
    assert agent.request_trade("a1", "CCC.DE", "buy", "x", amount=100, portfolio=pid)["status"] == "filled"
    assert agent.request_trade("a2", "CCC.DE", "buy", "x", amount=350, portfolio=pid)["code"] == "repeat"
    assert agent.request_trade("a3", "BBB.DE", "sell", "x", quantity=5, portfolio=pid)["status"] == "waiting"
    order = e.state()["waiting"][0]
    e.approve(order["order_id"], order["fingerprint"])
    market.prices |= {"AAA.DE": 11.0, "BBB.DE": 19.0, "CCC.DE": 5.5, INDEX: 104.0}
    p = _get(e, pid)
    assert p["count"] == {"user": 1, "approved": 1, "assistant": 1}
    assert [t["by"] for t in p["trades"]] == ["approved", "assistant", "user"]
    assert p["effect"]["start"] == pytest.approx(-10) and p["effect"]["user"] == pytest.approx(110 - 101.05)
    assert p["effect"]["approved"] == pytest.approx(5 * 20 * 0.9995 - 1 - 5 * 19)
    assert sum(p["effect"].values()) == pytest.approx(p["value"] - p["start_value"])
    assert p["index_pct"] == pytest.approx(4)
    gain = next(x for x in p["positions"] if x["symbol"] == "AAA.DE")["gain_pct"]
    assert gain == pytest.approx((110 / 101.05 - 1) * 100)


def test_a_missing_price_gives_no_result_instead_of_a_wrong_one(e, market):  # noqa: F811
    pid = _new(e)
    _hand(e, pid)
    del market.prices["AAA.DE"]
    p = _get(e, pid)
    assert (p["value"], p["result_pct"], p["effect"]["user"], p["missing"]) == (None, None, None, ["AAA.DE"])
    practice.record_values(e)
    assert _get(e, pid)["series"] == [{"day": p["created_at"][:10], "pct": 0.0, "index_pct": 0.0}]


def test_daily_values_become_a_chart_against_the_index(e, market):  # noqa: F811
    pid = _new(e)
    with get_connection() as conn:
        conn.execute("UPDATE practice_portfolios SET created_at = '2026-01-05T10:00:00+00:00' WHERE account_id = ?", (pid,))
        conn.execute("INSERT INTO practice_values VALUES (?, '2026-01-06', 1100, 102)", (pid,))
    market.prices[INDEX] = 110.0
    practice.record_values(e)
    practice.record_values(e)
    series = _get(e, pid)["series"]
    assert [(round(s["pct"], 6), round(s["index_pct"], 6)) for s in series] == [(0, 0), (10, 2), (0, 10)]


def test_a_damaged_log_shows_no_results(e):
    pid = _new(e)
    with get_connection() as conn:
        conn.execute("DROP TRIGGER trading_log_no_update")
        conn.execute("UPDATE trading_log SET actor = 'x' WHERE seq = 1")
    assert practice.overview(e)["log_ok"] is False
    with pytest.raises(ledger.LedgerBroken):
        _hand(e, pid)
    assert agent.portfolios() == [] and agent.portfolio_overview(pid) is None


# ── What the AI sees and does ─────────────────────────────────────────

def test_the_ai_sees_percentages_only(e):
    pid = _new(e, "Robot", "ai", cash=5000, goal="Dividends")
    agent.request_trade("a1", "AAA.DE", "buy", "x", percent_of_cash=5, portfolio=pid)
    assert agent.portfolios()[-1] == {"portfolio": pid, "name": "Robot", "goal": "Dividends", "run_by": "ai"}
    o = agent.portfolio_overview(pid)
    assert o["positions"][0]["weight_pct"] == pytest.approx(5, abs=0.1) and o["cash_pct"] == pytest.approx(95, abs=0.1)
    assert 0 < o["largest_automatic_buy_pct_of_cash"] <= 7
    assert not {"cash", "value", "quantity", "amount", "budget"} & set(json.dumps(o).replace('"', " ").split())


def test_assets_the_brokers_may_not_sell_are_refused_to_the_ai_and_flagged_to_the_user(e, monkeypatch):
    pid = _new(e)
    monkeypatch.setattr("investapp.services.trading.engine.not_sold_to", lambda *a: True)
    from investapp.models import UserProfile
    monkeypatch.setattr(AppRepository, "get_profile", lambda self, *a: (UserProfile.model_construct(), "x"))
    r = agent.request_trade("a1", "AAA.DE", "buy", "x", amount=50)
    assert r["code"] == "not_sold"
    review = practice.trade(e, pid, "h1", "AAA.DE", "buy", {"amount": 100}, "", None)["review"]
    assert "brokers" in review["asks"][0]


class _Api:
    def __init__(self, reply):
        self.reply, self.calls = reply, []
        self.beta = self.messages = self

    def create(self, **kw):
        from test_deep_dive import Response
        self.calls.append(kw)
        return Response(self.reply if isinstance(self.reply, str) else json.dumps(self.reply), kw["model"])


class _NoMacro:
    def get_context(self):
        return []


@pytest.fixture()
def advise(e, monkeypatch):
    monkeypatch.setattr(ai_budget, "_reservations", {})
    monkeypatch.setattr(market_context, "load_catalog", lambda: [])
    monkeypatch.setattr(slot, "_last", None)
    repo = AppRepository()
    AppSettingsService(repo).save({"ai_provider": "anthropic", "anthropic_api_key": "k"})

    class Snapshot:
        recommendations = [Recommendation(
            candidate=AssetCandidate(asset_id=s, symbol=s, name=n, asset_type="stock", regions=["Europe"],
                                     sectors=["Tech"], risk_level="balanced", notes=""),
            match_score=80, portfolio_role="core", reasons=[]) for s, n in (("AAA.DE", "Alpha AG"), ("BBB.DE", "Beta SE"))]
    monkeypatch.setattr(AppRepository, "get_latest_snapshot", lambda self, *a: Snapshot())

    def make(pid, reply):
        api, settings = _Api(reply), AppSettingsService(repo)
        client = AiClient(repo, settings, AiBudget(repo, settings), anthropic_factory=lambda key: api)
        return practice_ai.PracticeAdvisor(repo, client, settings, pid, macro=_NoMacro()), api
    return make


def _idea(symbol="AAA.DE", side="buy", percent=5, reason="Cheap"):
    return {"symbol": symbol, "side": side, "percent": percent, "reason": reason}


def test_ai_ideas_go_through_the_same_checks_as_any_request(e, advise):
    pid = _new(e, "Robot", "ai", cash=4000)
    e.lock_asset("BBB.DE")
    advisor, api = advise(pid, {"comment": "Plan", "trades": [
        _idea(), _idea("BBB.DE"), _idea("CCC.DE"), _idea("AAA.DE", "sell", 100)]})
    assert advisor.refusal() is None and 0 < advisor.estimate() < 1
    result = advisor.run()
    assert [t["status"] for t in result["trades"]] == ["filled", "refused", "refused", "waiting"]
    assert "locked" in result["trades"][1]["message"] and "not among" in result["trades"][2]["message"]
    assert _get(e, pid)["count"]["assistant"] == 1
    prompt = api.calls[0]["messages"][0]["content"]
    assert "4000" not in prompt and "1000" not in prompt and len(api.calls) == 1


def test_all_the_cash_can_be_split_over_several_buys(e, advise):
    controls.change({"budget": 9000, "max_trade": 9000, "max_asset": 9000, "max_day_value": 9000}, PASSWORD)
    pid = _new(e, "Robot", "ai", cash=4000)
    advisor, _ = advise(pid, {"comment": "", "trades": [_idea(percent=50), _idea("BBB.DE", percent=50)]})
    assert [t["status"] for t in advisor.run()["trades"]] == ["filled", "filled"]
    p = _get(e, pid)
    assert p["cash"] < 40 and p["positions"][0]["value"] == pytest.approx(p["positions"][1]["value"], rel=0.02)


@pytest.mark.parametrize("reply", [
    "no", "[]", {"comment": "x"}, {"comment": "x", "trades": [_idea(), _idea(percent=0)]},
    {"comment": "x", "trades": [_idea(percent="all")]}, {"comment": "x", "trades": [_idea(side="short")]},
    {"comment": "x", "trades": [_idea(percent=True)]}, {"comment": "x", "trades": [{"symbol": "AAA.DE"}]},
])
def test_an_unreadable_plan_trades_nothing(e, advise, reply):
    pid = _new(e, "Robot", "ai")
    advisor, _ = advise(pid, reply)
    assert advisor.run()["status"] == "unparseable" and _get(e, pid)["trades"] == []


def test_the_ai_is_not_asked_when_it_may_not_trade(e, advise):
    mine, robots = _new(e, "Mine"), _new(e, "Robot", "ai")
    assert "may not trade" in advise(mine, "")[0].refusal()
    _hold("AAA.DE", 7)
    copy = _new(e, "Copy", "ai", copy=True)
    assert "real holdings" in advise(copy, "")[0].refusal()
    AppSettingsService(AppRepository()).save({"ai_share_portfolio_weights": "1"})
    assert advise(copy, "")[0].refusal() is None
    controls.change({"level": 1}, None)
    assert "advice" in advise(robots, "")[0].refusal()
    e.pause("user", "x")
    advisor, api = advise(robots, "")
    slot.try_acquire_ai_slot(practice_ai.SLOT_KIND, robots)
    practice_ai.run_recorded(advisor)
    assert "paused" in slot.last()["detail"] and api.calls == [] and slot.current_job() is None


# ── Endpoints and page ────────────────────────────────────────────────

def test_endpoints(e):
    client = TestClient(create_app())
    body = {"name": "Web", "cash": 500, "run_by": "me"}
    made = client.post("/api/trading/practice", json=body).json()
    pid = made["portfolios"][-1]["account_id"]
    assert made["done"] == [] and client.get("/api/trading/practice").json()["portfolios"][-1]["name"] == "Web"
    assert client.post("/api/trading/practice", json={**body, "name": "AI", "run_by": "ai"}).json()["password_needed"]
    assert client.post("/api/trading/practice", json={**body, "cash": 0, "name": "Z"}).status_code == 422
    url = f"/api/trading/practice/{pid}"
    order = {"request_id": "w1", "symbol": "AAA.DE", "side": "buy", "amount": 100}
    review = client.post(f"{url}/trade", json=order).json()["review"]
    done = client.post(f"{url}/trade", json={"request_id": "w1", "symbol": "AAA.DE", "side": "buy",
                                             "quantity": review["quantity"], "seen_unit": review["unit_value"]})
    assert done.json()["done"]["status"] == "filled" and len(done.json()["portfolios"][-1]["trades"]) == 1
    assert client.post(f"{url}/trade", json={**order, "request_id": "w2", "amount": 9e9}).status_code == 409
    assert client.post(f"{url}/run-by", json={"run_by": "both"}).status_code == 403
    assert client.post(f"{url}/close").json()["portfolios"][-1]["name"] != "Web"
    assert client.post(f"{url}/close").status_code == 404
    evil = {"origin": "https://evil.example"}
    assert client.post("/api/trading/practice", json=body, headers=evil).status_code == 403
    assert client.post("/api/ai/practice/estimate", json={"portfolio": pid}).json()["ok"] is False
    assert client.post("/api/ai/practice/run", json={"portfolio": pid}).json()["ok"] is False


def test_limits_fixture_is_automatic():
    assert LIMITS["level"] == 5  # the tests above rely on it
