"""Experiments: a fixed list, forecasts written down first, rivals without research, regular reviews.
Also dividends and share splits in practice portfolios."""
import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from test_practice import _get, _hand, _idea, _new, advise, e  # noqa: F401 (fixtures)
from test_trading_engine import PASSWORD, eng, market  # noqa: F401 (fixtures)

from investapp.app import create_app
from investapp.models import NewsItem
from investapp.services import practice_ai
from investapp.services.analysis import slot
from investapp.services.providers import YahooQuoteProvider
from investapp.services.trading import agent, controls, experiment, ledger, practice
from investapp.services.trading.engine import ApprovalError
from investapp.services.trading.payouts import Payout
from investapp.services.true_returns import Closes
from investapp.storage import AppRepository, get_connection

LIST = ["AAA.DE", "BBB.DE", "CCC.DE", "DDD.DE"]
TODAY = datetime.now(UTC).date()


@pytest.fixture(autouse=True)
def _fourth(market, request):  # noqa: F811
    market.prices["DDD.DE"] = 40.0
    request.getfixturevalue("e")
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO asset_catalog (asset_id, symbol, name, asset_type, isin, price_currency, source, "
            "data_quality, active, created_at, updated_at) "
            "VALUES ('ddd', 'DDD.DE', 'Delta SE', 'stock', 'DE4', 'EUR', 'curated', 'unverified', 0, 'x', 'x')")


def _experiment(e, run_by="ai", companies=LIST, months=6, name="Test", cash=1000):  # noqa: F811
    practice.create(e, name, "", cash, False, run_by, PASSWORD, companies, months)
    return practice._rows()[-1]["account_id"]


def _shift(pid, days, ends_in=None):
    """Pretend the portfolio was opened that many days ago."""
    start = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    with get_connection() as conn:
        conn.execute("UPDATE practice_portfolios SET created_at = ? WHERE account_id = ?", (start, pid))
        conn.execute("UPDATE sim_accounts SET created_at = ? WHERE account_id = ?", (start, pid))
        if ends_in is not None:
            conn.execute("UPDATE practice_portfolios SET ends_on = ? WHERE account_id = ?",
                         ((TODAY + timedelta(days=ends_in)).isoformat(), pid))


def _line(start, per_day, back=260):
    """Closes for every calendar day up to today, moving by a fixed amount."""
    days = [TODAY - timedelta(days=n) for n in range(back, -1, -1)]
    return Closes(days, [start + per_day * i for i in range(len(days))], "EUR")


# ── The list ──────────────────────────────────────────────────────────

def test_only_the_listed_companies_can_be_traded(e):  # noqa: F811
    pid = _experiment(e, "both", ["AAA.DE", "BBB.DE", "DDD.DE", "CCC.DE", "AAA.DE"])
    p = _get(e, pid)
    assert [c["symbol"] for c in p["experiment"]["companies"]] == LIST
    # DDD.DE was not in the active list; on an experiment's list it can be traded all the same.
    assert agent.request_trade("a1", "DDD.DE", "buy", "x", amount=100, portfolio=pid)["code"] != "unknown_asset"
    with get_connection() as conn:
        conn.execute("DELETE FROM practice_companies WHERE symbol = 'CCC.DE'")
    assert agent.request_trade("a2", "CCC.DE", "buy", "x", amount=100, portfolio=pid)["code"] == "not_on_list"
    with pytest.raises(ApprovalError, match="on its list"):
        _hand(e, pid, symbol="CCC.DE")
    assert _hand(e, pid)["status"] == "filled"


@pytest.mark.parametrize("change, text", [
    ({"companies": LIST[:3]}, "4 to 20"), ({"companies": [*LIST, "NOPE"]}, "not a company"),
    ({"months": 5}, "how long"), ({"copy_holdings": True}, "from cash"),
])
def test_a_wrong_list_makes_no_portfolio(e, change, text):  # noqa: F811
    args = {"name": "X", "goal": "", "cash": 1000, "copy_holdings": False, "run_by": "me", "password": None,
            "companies": LIST, **change}
    with pytest.raises(controls.ControlError, match=text):
        practice.create(e, **args)
    assert len(practice._rows()) == 1


def test_a_company_without_a_price_is_named(e, market):  # noqa: F811
    del market.prices["CCC.DE"]
    with pytest.raises(controls.ControlError, match="CCC.DE"):
        _experiment(e)


# ── Rivals ────────────────────────────────────────────────────────────

def test_rivals_follow_their_rule_and_pay_costs(e, market):  # noqa: F811
    pid = _experiment(e)
    _shift(pid, 10)
    market.history = {"AAA.DE": _line(100, 1), "BBB.DE": _line(100, 0), "CCC.DE": _line(100, 0.5), "DDD.DE": _line(400, -1)}
    practice.record_values(e)
    with get_connection() as conn:
        found = json.loads(conn.execute("SELECT rivals_json FROM practice_portfolios WHERE account_id = ?", (pid,)).fetchone()["rivals_json"])
    assert found["days"][0] == (TODAY - timedelta(days=10)).isoformat()
    assert found["as_of"] == (TODAY - timedelta(days=1)).isoformat()  # today's price is not a close yet
    assert set(found["rule_units"]) == {"AAA.DE", "CCC.DE"} and set(found["equal_units"]) == set(LIST)
    # Equal parts: four buys of 250, each with the least fee of 1 and 0.05% slippage.
    assert found["equal"][0] == pytest.approx(-(4 + 0.5) / 1000 * 100, abs=0.001)
    first = {s: market.history[s].on(TODAY - timedelta(days=10)) for s in LIST}
    last = {s: market.history[s].on(TODAY - timedelta(days=1)) for s in LIST}
    growth = sum(last[s] / first[s] for s in LIST) / 4
    assert found["equal"][-1] == pytest.approx((growth * 0.9955 - 1) * 100, abs=0.001)
    assert found["random"][0] <= found["equal"][-1] <= found["random"][1]
    # Shown at the prices the portfolio itself is valued at.
    market.prices |= {s: market.history[s].prices[-1] for s in LIST}
    shown = _get(e, pid)["experiment"]["rivals"]
    assert shown["rule_pct"] > shown["equal_pct"] and shown["rule_holds"] == ["AAA.DE", "CCC.DE"]


def test_an_outage_keeps_the_last_comparison_and_a_dropped_company_does_not_stop_it(e, market):  # noqa: F811
    pid = _experiment(e)
    _shift(pid, 10)
    practice.record_values(e)
    assert _get(e, pid)["experiment"]["rivals"] is None
    market.history = {s: _line(100, 1) for s in LIST}
    practice.record_values(e)
    before = _get(e, pid)["experiment"]["rivals"]
    market.history = {}
    practice.record_values(e)
    assert _get(e, pid)["experiment"]["rivals"] == before
    gone = _line(100, 1)
    market.history = {s: _line(100, 2) for s in LIST[1:]}
    market.stored_closes = lambda symbol, since: Closes(gone.days[:-5], gone.prices[:-5], "EUR")
    practice.record_values(e)
    assert _get(e, pid)["experiment"]["rivals"]["equal_pct"] != before["equal_pct"]


def test_foreign_companies_are_followed_in_the_portfolios_currency(market):  # noqa: F811
    dollars = _line(100, 0)
    market.history = {"X": Closes(dollars.days, dollars.prices, "USD"), "USDEUR=X": _line(1.0, 0.001)}
    prices = experiment.load_prices(market, ["X"], "EUR", TODAY - timedelta(days=5))
    assert prices.on("X", TODAY) == pytest.approx(100 * 1.26)


# ── Forecasts ─────────────────────────────────────────────────────────

def _odds(**chances):
    return {s: {"chance": float(chances.get(s[:3], 50)), "reason": "r"} for s in LIST}


def test_a_forecast_covers_every_company_and_stands_until_its_day(e):  # noqa: F811
    pid, mine = _experiment(e), _experiment(e, "me", name="Mine")
    assert agent.portfolio_overview(pid)["forecast_until"] == (TODAY + timedelta(days=28)).isoformat()
    partial = _odds()
    del partial["AAA.DE"]
    assert not agent.record_forecast(pid, partial)
    assert not agent.record_forecast(mine, _odds())
    assert agent.record_forecast(pid, _odds(AAA=70))
    assert not agent.record_forecast(pid, _odds(AAA=10))
    p = _get(e, pid)
    assert p["forecasts"][0]["odds"]["AAA.DE"] == {"chance": 70, "reason": "r", "beat": None}
    assert agent.portfolio_overview(pid)["forecast_until"] is None and p["score"] is None
    _shift(pid, 100, ends_in=5)
    assert experiment.forecast_until([], pid, experiment.terms(pid)) is None  # too close to the end


def test_forecasts_are_settled_once_and_scored_against_the_rule(e, market, monkeypatch):  # noqa: F811
    pid = _experiment(e)
    _shift(pid, 40)
    stamp = datetime.now(UTC) - timedelta(days=35)
    monkeypatch.setattr(experiment, "_today", lambda: stamp.date())
    monkeypatch.setattr(ledger, "now_iso", lambda: stamp.isoformat(timespec="seconds"))
    assert agent.record_forecast(pid, _odds(AAA=80, BBB=40, CCC=60))
    monkeypatch.undo()
    # AAA rises most by far, so only it beats the average; the rule had picked AAA and CCC.
    market.history = {"AAA.DE": _line(100, 5), "BBB.DE": _line(100, 0), "CCC.DE": _line(100, 0.1), "DDD.DE": _line(100, -0.1)}
    events = e._read("")[0]
    row = next(r for r in practice._rows() if r["account_id"] == pid)
    experiment.refresh(market, row, events, False)
    experiment.refresh(market, row, events, False)  # with the old events: still only one result
    events = e._read("")[0]
    assert [x["kind"] for x in events].count("forecast_result") == 1
    s = experiment.score(events, pid)
    assert (s["settled"], s["sided"], s["right"], s["rule_right"]) == (4, 3, 2, 2)
    miss = (0.2 ** 2 + 0.4 ** 2 + 0.6 ** 2 + 0.5 ** 2) / 4
    assert s["better_than_coin_pct"] == pytest.approx((1 - miss / 0.25) * 100, abs=0.1)


def test_a_forecast_waits_for_missing_prices_and_then_leaves_the_company_open():
    made, until = TODAY - timedelta(days=40), TODAY - timedelta(days=5)
    gone = Closes([TODAY - timedelta(days=100)], [5.0], "EUR")
    prices = experiment.Prices({"A": _line(100, 1), "B": _line(100, 0), "C": gone}, {},
                               [TODAY - timedelta(days=n) for n in range(60, 0, -1)])
    assert experiment.outcome(prices, made, until, TODAY) is None
    assert experiment.outcome(prices, made, TODAY, TODAY) is None  # the day is not over
    late = experiment.outcome(prices, made, until, until + timedelta(days=11))
    assert late["beat"] == {"A": True, "B": False, "C": None}


# ── The last day ──────────────────────────────────────────────────────

def test_the_result_of_the_last_day_is_kept_and_nothing_trades_after_it(e, market):  # noqa: F811
    pid = _experiment(e, "both")
    _hand(e, pid, amount=100)
    assert agent.request_trade("a1", "BBB.DE", "buy", "x", amount=200, portfolio=pid)["status"] == "filled"
    practice.set_review_every(pid, 7)
    _shift(pid, 200, ends_in=0)
    with pytest.raises(ApprovalError, match="has ended"):
        _hand(e, pid, request_id="h9")
    assert agent.request_trade("a2", "CCC.DE", "buy", "x", amount=50, portfolio=pid)["code"] == "ended"
    market.prices["AAA.DE"] = 11.0
    practice.record_values(e)
    kept = _get(e, pid)
    assert kept["result_pct"] > 0 and kept["review_every"] == 0 and kept["run_by"] == "both"
    market.prices |= {"AAA.DE": 5.0, "BBB.DE": 1.0}
    practice.record_values(e)
    assert _get(e, pid)["result_pct"] == kept["result_pct"]
    e.check_now()
    assert not e.controls().paused and pid not in e.controls().accounts
    for change in (lambda: practice.set_run_by(pid, "ai", PASSWORD), lambda: practice.set_review_every(pid, 7)):
        with pytest.raises(controls.ControlError, match="ended"):
            change()


# ── The AI's review ───────────────────────────────────────────────────

class _News:
    def fetch_news_for_symbols(self, symbols, max_symbols=6):
        return [NewsItem(title=f"{symbols[0]} wins a large order", summary="", url="", published_at="today",
                         symbols=symbols, sentiment="neutral", source="x")]


def _reply(**extra):
    return {"comment": "Plan", "trades": [_idea(percent=5)],
            "odds": [{"symbol": s, "chance": 55, "reason": "ok"} for s in LIST], **extra}


def _advisor(advise, pid, reply):  # noqa: F811
    advisor, api = advise(pid, reply)
    advisor._news = _News()
    return advisor, api


def test_a_review_sees_the_list_and_records_its_odds(e, advise, monkeypatch):  # noqa: F811
    monkeypatch.setattr(AppRepository, "get_latest_snapshot", lambda self, *a: None)  # no ranking needed
    pid = _experiment(e, cash=4321)
    advisor, api = _advisor(advise, pid, _reply())
    assert advisor.refusal() is None and 0 < advisor.estimate() < 0.5
    slot.try_acquire_ai_slot(practice_ai.SLOT_KIND, pid)
    outcome = practice_ai.run_recorded(advisor)
    assert outcome["result"]["forecast"] is True and outcome["result"]["trades"][0]["status"] == "filled"
    call = api.calls[0]
    prompt = json.loads(call["messages"][0]["content"])
    assert [c["symbol"] for c in prompt["candidates"]] == LIST
    assert prompt["candidates"][0]["headlines"][0]["title"] == "AAA.DE wins a large order"
    assert "4321" not in call["messages"][0]["content"] and '"odds"' in call["system"] and "<" + "ODDS" not in call["system"]
    p = _get(e, pid)
    assert len(p["forecasts"]) == 1 and p["reviews"][0]["comment"] == "Plan" and p["reviews"][0]["status"] == "done"
    second, api = _advisor(advise, pid, _reply())
    second.run()
    assert '"odds"' not in api.calls[0]["system"] and len(_get(e, pid)["forecasts"]) == 1


@pytest.mark.parametrize("odds", [
    [], None, [{"symbol": "AAA.DE", "chance": 50}], [{"symbol": s, "chance": 150} for s in LIST],
    [{"symbol": s, "chance": "high"} for s in LIST], [{"symbol": s, "chance": 50} for s in [*LIST, "AAA.DE"]],
])
def test_unusable_odds_are_not_recorded_and_said(e, advise, odds):  # noqa: F811
    pid = _experiment(e)
    advisor, _ = _advisor(advise, pid, _reply(odds=odds))
    slot.try_acquire_ai_slot(practice_ai.SLOT_KIND, pid)
    practice_ai.run_recorded(advisor)
    p = _get(e, pid)
    assert p["forecasts"] == [] and "no forecast" in p["reviews"][0]["detail"] and p["count"]["assistant"] == 1


def test_regular_reviews_run_when_due_and_tell_when_trades_wait(e, market, advise, monkeypatch):  # noqa: F811
    pid = _experiment(e)
    made = []

    def make(portfolio):
        advisor, api = _advisor(advise, portfolio, _reply())
        made.append(api)
        return advisor
    practice_ai.run_due_reviews(AppRepository(), make)
    assert made == []  # off until the user turns it on
    practice.set_review_every(pid, 7)
    market.age = timedelta(hours=3)
    practice_ai.run_due_reviews(AppRepository(), make)
    assert made == []  # the markets are closed
    market.age = timedelta(minutes=1)
    controls.change({"level": 2}, None)
    slot.try_acquire_ai_slot("other")
    practice_ai.run_due_reviews(AppRepository(), make)
    slot.release_ai_slot()
    assert _get(e, pid)["reviews"] == []
    practice_ai.run_due_reviews(AppRepository(), make)
    practice_ai.run_due_reviews(AppRepository(), make)
    reviews = _get(e, pid)["reviews"]
    assert len(reviews) == 1 and reviews[0]["scheduled"] and reviews[0]["trades"][0]["status"] == "waiting"
    alerts = [a for a in AppRepository().list_alerts() if a.title == "Practice trades wait for you"]
    assert len(alerts) == 1 and "One trade waits" in alerts[0].message
    with get_connection() as conn:
        conn.execute("UPDATE practice_reviews SET created_at = ?",
                     ((datetime.now(UTC) - timedelta(days=7)).isoformat(),))
    assert agent.due_reviews() == [pid]


def test_a_review_that_cannot_run_costs_nothing_and_is_not_piled_up(e, advise):  # noqa: F811
    pid = _experiment(e)
    practice.set_review_every(pid, 28)
    e.pause("user", "x")
    for _ in range(2):
        with get_connection() as conn:
            conn.execute("UPDATE practice_reviews SET created_at = '2026-01-01T00:00:00+00:00'")
        practice_ai.run_due_reviews(AppRepository(), lambda p: advise(p, "")[0])
    reviews = _get(e, pid)["reviews"]
    assert [(r["status"], r["cost_usd"]) for r in reviews] == [("skipped", 0)] and "paused" in reviews[0]["detail"]
    assert agent.due_reviews() == []  # not again within the day


# ── Dividends and splits ──────────────────────────────────────────────

def _at(hours):
    return datetime.now(UTC) + timedelta(hours=hours)


def _payout(kind, hours, amount, symbol="AAA.DE"):
    at = _at(hours)
    return Payout(symbol, kind, at, at.date().isoformat(), amount, "" if kind == "split" else "EUR")


def test_a_split_and_a_dividend_change_the_portfolio_once(e, market, monkeypatch):  # noqa: F811
    pid = _new(e, "Both", "both")
    _shift(pid, 5)
    assert agent.request_trade("a1", "AAA.DE", "buy", "x", amount=200, portfolio=pid)["status"] == "filled"
    _hand(e, pid, amount=100)
    cash = _get(e, pid)["cash"]
    later = datetime.now(UTC) + timedelta(hours=2)
    monkeypatch.setattr("investapp.services.trading.engine._now", lambda: later)
    market.paid = {"AAA.DE": [_payout("dividend", 0.5, 0.5), _payout("split", 1, 10)]}
    market.prices["AAA.DE"] = 0.95
    assert e.settle_payouts(pid) and not e.settle_payouts(pid)
    p = _get(e, pid)
    assert p["positions"][0]["quantity"] == pytest.approx(300) and p["cash"] == pytest.approx(cash + 15)
    assert p["dividends"] == pytest.approx(15)
    assert sum(p["effect"].values()) == pytest.approx(p["value"] - p["start_value"])
    assert p["effect"]["user"] == pytest.approx(100 * 0.95 + 5 - 101.05)
    book = e._read(pid)[2]
    assert book.pockets["AAA.DE"].quantity == pytest.approx(200) and book.realised == pytest.approx(10)
    # The automation still knows all of its own shares.
    monkeypatch.setattr(market, "last_close", lambda symbol, today: 0.95)
    assert e.request("a2", "AAA.DE", "sell", "x", {"quantity": 200}, pid)["code"] != "own_shares"


def test_a_payout_found_late_counts_the_shares_held_at_the_time(e, market, monkeypatch):  # noqa: F811
    pid = _new(e)
    _shift(pid, 5)
    _hand(e, pid, amount=100)
    ex = datetime.now(UTC) + timedelta(seconds=1)
    monkeypatch.setattr(market, "quotes", lambda symbols, q=market.quotes: {
        s: type(p)(p.price, p.currency, ex + timedelta(seconds=5)) for s, p in q(symbols).items()})
    practice.trade(e, pid, "h2", "AAA.DE", "buy", {"amount": 100}, "", 10.0)
    monkeypatch.setattr("investapp.services.trading.engine._now", lambda: ex + timedelta(hours=1))
    market.paid = {"AAA.DE": [Payout("AAA.DE", "dividend", ex, ex.date().isoformat(), 1.0, "EUR")]}
    e.settle_payouts(pid)
    assert _get(e, pid)["dividends"] == pytest.approx(10)  # the 20 shares of now were 10 then


def test_a_split_is_not_taken_for_a_loss(e, market, monkeypatch):  # noqa: F811
    pid = _new(e, "Robot", "ai", cash=5000)
    _shift(pid, 5)
    agent.request_trade("a1", "AAA.DE", "buy", "x", amount=300, portfolio=pid)
    later = datetime.now(UTC) + timedelta(hours=2)
    monkeypatch.setattr("investapp.services.trading.engine._now", lambda: later)
    market.paid = {"AAA.DE": [_payout("split", 1, 10)]}
    market.prices["AAA.DE"] = 1.0
    e.check_now()
    e.check_now()
    assert not e.controls().paused and e._broker.account(pid).positions["AAA.DE"] == pytest.approx(300)


def test_yahoos_payouts_are_read_with_their_time_and_currency(monkeypatch):
    def answer(request):
        assert request.url.params["events"] == "div,splits"
        return httpx.Response(200, json={"chart": {"result": [{
            "meta": {"currency": "GBp", "exchangeTimezoneName": "Europe/London"},
            "events": {"dividends": {"1": {"amount": 40.0, "date": 1762502400}},
                       "splits": {"2": {"date": 1763107200, "numerator": 2, "denominator": 1}}}}]}})
    found = YahooQuoteProvider(httpx.MockTransport(answer)).fetch_payouts("X.L", "2025-01-01")
    assert found["dividends"][0][1:] == ("2025-11-07", 40.0) and found["splits"][0][1:] == ("2025-11-14", 2.0)
    down = YahooQuoteProvider(httpx.MockTransport(lambda request: httpx.Response(500)))
    assert down.fetch_payouts("X.L", "2025-01-01") is None
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "multi")
    from investapp.config import get_settings
    from investapp.services.trading import prices
    get_settings.cache_clear()
    monkeypatch.setattr(prices, "_payouts", {})
    monkeypatch.setattr(YahooQuoteProvider, "fetch_payouts", lambda self, symbol, since: found)
    dividend, split = prices.Market(AppRepository()).payouts("X.L", "2025-01-01")
    # In pounds, and per share as it was before the later split.
    assert (dividend.amount, dividend.currency, split.kind) == (pytest.approx(0.8), "GBP", "split")


# ── Endpoints ─────────────────────────────────────────────────────────

def test_endpoints(e):  # noqa: F811
    client = TestClient(create_app())
    with get_connection() as conn:
        conn.executemany("INSERT INTO asset_index_memberships (symbol, index_code) VALUES (?, 'DAX')", [(s,) for s in LIST])
    drawn = client.get("/api/trading/practice/companies?index=DAX&count=2").json()
    assert len(drawn) == 2 and {d["symbol"] for d in drawn} <= set(LIST[:3])  # DDD.DE has no confirmed price
    body = {"name": "Web", "cash": 500, "run_by": "me", "companies": LIST, "months": 3}
    p = client.post("/api/trading/practice", json=body).json()["portfolios"][-1]
    assert date.fromisoformat(p["experiment"]["ends_on"]) > TODAY + timedelta(days=80)
    url = f"/api/trading/practice/{p['account_id']}/reviews"
    assert client.post(url, json={"every_days": 7}).json()["portfolios"][-1]["review_every"] == 7
    assert client.post(url, json={"every_days": 1}).status_code == 422
    assert client.post("/api/trading/practice", json={**body, "name": "Z", "companies": ["AAA.DE"]}).status_code == 422


# ── The page ──────────────────────────────────────────────────────────

def test_the_page_offers_experiments_and_shows_their_state(e):  # noqa: F811
    with TestClient(create_app()) as client:
        page = client.get("/").text
    for part in ('name="practice-new-what" value="list"', 'id="practice-new-months"', 'id="practice-every"',
                 'id="practice-rivals"', 'id="practice-list"'):
        assert part in page
    # The cost is shown before regular looks are turned on, and the button turns them on.
    turn_on = page[page.index("async function practiceEvery("):page.index("function practiceEveryOn(")]
    assert turn_on.index("_practiceAiPost('estimate')") < turn_on.index("practiceEveryOn(")
    for kind in ("payout", "forecast", "forecast_result"):
        assert f"case '{kind}'" in page
    assert "receive no dividends" not in page


def test_every_field_the_page_reads_is_sent(e):  # noqa: F811
    p = _get(e, _experiment(e))
    assert {"dividends", "experiment", "review_every", "reviews", "forecasts", "score"} <= p.keys()
    assert {"ends_on", "ended", "companies", "rivals"} == p["experiment"].keys()
    assert {"symbol", "name", "weight_pct", "move_pct"} == p["experiment"]["companies"][0].keys()
