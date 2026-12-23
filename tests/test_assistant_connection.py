"""The connection for another assistant: who gets in, what it can learn, and that nothing happens
without the person."""
import json
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from test_assistant_chat import ASSETS
from test_auth import PASSWORD, USER
from test_trading_engine import eng, market  # noqa: F401

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import AssetCandidate
from investapp.services.app_settings import CONNECTION_KEY
from investapp.services.assistant import connection, tools
from investapp.services.assistant import service as service_module
from investapp.services.assistant.changes import ChangeLog
from investapp.services.profile import ProfileService
from investapp.storage import AppRepository, get_connection, init_db

META = "io.modelcontextprotocol/"
TRADED = AssetCandidate(asset_id="aaa", symbol="AAA.DE", name="Alpha AG", asset_type="stock", regions=["Europe"],
                        sectors=["energy"], risk_level="growth", notes="", price_currency="EUR")


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "mcp.db"))
    for module in (service_module, tools):
        monkeypatch.setattr(module, "load_catalog", lambda: [*ASSETS, TRADED])
    monkeypatch.setattr(tools.market_context, "build", lambda repo: {"macro": [], "regions": {}})
    monkeypatch.setattr(connection, "_prices", NS(fetch_historical_prices=lambda *a: []))
    monkeypatch.setattr(tools, "_news", NS(fetch_market_news=lambda: [], fetch_news_for_symbols=lambda s: []))
    init_db()
    repo = AppRepository()
    repo.save_profile(ProfileService().default_profile().model_copy(
        update={"lump_sum_amount": 7777, "monthly_budget": 333}))
    return repo


@pytest.fixture()
def web(repo):
    return TestClient(create_app())


@pytest.fixture()
def key(web):
    return make_key(web)


def make_key(web):
    return web.post("/api/connection", json={"accepted": True}).json()["key"]


def share(web, **what):
    return web.put("/api/connection/shares", json=what).json()["shares"]


def old(web, key, method, **params):
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    headers={"Authorization": f"Bearer {key}", "MCP-Protocol-Version": "2025-11-25"})


def new(web, key, method, headers=None, version="2026-07-28", **params):
    params["_meta"] = {f"{META}protocolVersion": version, f"{META}clientCapabilities": {}}
    sent = {"Authorization": f"Bearer {key}", "MCP-Protocol-Version": version, "Mcp-Method": method}
    if "name" in params:
        sent["Mcp-Name"] = params["name"]
    sent |= headers or {}
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": "a", "method": method, "params": params},
                    headers={k: v for k, v in sent.items() if v is not None})


def use(web, key, name, **args):
    result = new(web, key, "tools/call", name=name, arguments=args).json()["result"]
    return result["content"][0]["text"], result["isError"]


# --- Who gets in -----------------------------------------------------------------------------

def test_it_is_off_until_a_key_is_made_and_off_again_after(web, repo):
    off = {"since": None, "shares": {"profile": False, "holdings": False, "weights": False}}
    assert web.get("/api/connection").json() == off
    for body in (None, {}, {"accepted": False}):  # the warning comes first
        assert web.post("/api/connection", json=body).status_code == 422
    assert web.put("/api/connection/shares", json={"profile": True}).status_code == 409
    assert web.get("/api/connection").json() == off
    assert old(web, "", "ping").status_code == old(web, "investapp_x", "ping").status_code == 404
    first = make_key(web)
    assert share(web, holdings=True, profile=True)["holdings"]
    assert old(web, first, "ping").json()["result"] == {}
    second = make_key(web)
    assert web.get("/api/connection").json()["shares"]["holdings"]
    assert old(web, first, "ping").status_code == 401 and old(web, second, "ping").status_code == 200
    assert "key" not in web.get("/api/connection").json()
    assert web.delete("/api/connection").json() == off
    assert old(web, second, "ping").status_code == 404


def test_the_key_is_kept_as_a_hash_and_settings_cannot_set_it(web, key, repo):
    kept = repo.get_setting(CONNECTION_KEY)
    assert key not in kept
    web.post("/api/config/", json={CONNECTION_KEY: "x"})
    assert repo.get_setting(CONNECTION_KEY) == kept
    assert kept not in web.get("/api/config/").text


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer ", "Bearer wrong", "Basic abc"])
def test_wrong_keys_are_refused(web, key, header):
    answer = web.post("/mcp", json={}, headers={"Authorization": header})
    assert answer.status_code == 401 and answer.headers["www-authenticate"] == "Bearer"


def test_with_a_login_the_key_opens_this_path_only(repo, monkeypatch):
    monkeypatch.setenv("INVESTAPP_AUTH_USERNAME", USER)
    monkeypatch.setenv("INVESTAPP_AUTH_PASSWORD", PASSWORD)
    get_settings.cache_clear()
    web, key = TestClient(create_app()), connection.create_key(repo)
    assert old(web, key, "ping").status_code == 200
    bearer = {"Authorization": f"Bearer {key}"}
    for path in ("/api/connection", "/api/assistant/", "/mcp/x"):
        assert web.get(path, headers=bearer).status_code == 401, path
    assert web.post("/api/connection", headers=bearer, json={"accepted": True}).status_code == 401
    assert web.put("/api/connection/shares", headers=bearer, json={"profile": True}).status_code == 401


def test_other_websites_are_refused(web, key):
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert web.post("/mcp", json={}, headers=headers | {"Authorization": f"Bearer {key}"}).status_code == 403


# --- The protocol ----------------------------------------------------------------------------

def test_the_current_version(web, key):
    found = new(web, key, "server/discover").json()["result"]
    assert found["supportedVersions"][0] == "2026-07-28" and found["resultType"] == "complete"
    assert found["_meta"][f"{META}serverInfo"]["name"] == "investapp"
    listed = new(web, key, "tools/list").json()["result"]
    assert listed["ttlMs"] > 0 and listed["cacheScope"] == "private"
    assert [t["name"] for t in listed["tools"]] == [
        "find_asset", "get_asset", "get_situation", "get_markets", "request_change", "get_practice", "request_trade"]


@pytest.mark.parametrize(("headers", "version", "status", "code"), [
    ({"Mcp-Method": "tools/call"}, "2026-07-28", 400, -32020),
    ({"Mcp-Method": None}, "2026-07-28", 400, -32020),
    ({"MCP-Protocol-Version": None}, "2026-07-28", 400, -32020),
    ({"MCP-Protocol-Version": "2025-11-25"}, "2026-07-28", 400, -32020),
    ({}, "2099-01-01", 400, -32022),
])
def test_headers_and_version_are_checked(web, key, headers, version, status, code):
    answer = new(web, key, "tools/list", headers, version)
    assert (answer.status_code, answer.json()["error"]["code"]) == (status, code)


def test_names_in_headers_and_unknown_things(web, key):
    args = {"name": "find_asset", "arguments": {"query": "Enel"}}
    assert new(web, key, "tools/call", {"Mcp-Name": "get_asset"}, **args).json()["error"]["code"] == -32020
    assert new(web, key, "tools/call", {"Mcp-Name": "=?base64?ZmluZF9hc3NldA==?="}, **args).status_code == 200
    assert new(web, key, "tools/call", {"Mcp-Name": "=?base64?!?="}, **args).status_code == 400
    unknown = new(web, key, "resources/list")
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, -32601)
    assert new(web, key, "tools/call", name="calculate", arguments={}).json()["error"]["code"] == -32602
    assert old(web, key, "tools/call", name=["x"]).json()["error"]["code"] == -32602
    assert old(web, key, "nope").json()["error"]["code"] == -32601


def test_the_version_before_it(web, key):
    head = {"Authorization": f"Bearer {key}"}
    hello = web.post("/mcp", headers=head, json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}}).json()
    assert hello["result"]["protocolVersion"] == "2025-06-18"
    note = web.post("/mcp", headers=head, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (note.status_code, note.content) == (202, b"")
    assert len(old(web, key, "tools/list").json()["result"]["tools"]) == 7
    assert web.get("/mcp", headers=head).status_code == web.delete("/mcp", headers=head).status_code == 405


@pytest.mark.parametrize("raw", ["nope", "[]", "7", '{"jsonrpc":"2.0","id":1}', "[" * 9000,
                                 '{"jsonrpc":"2.0","id":{},"method":"ping"}', '{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}',
                                 r'{"jsonrpc":"2.0","id":"\ud800","method":"ping"}'])
def test_broken_messages_get_an_error(web, key, raw):
    answer = web.post("/mcp", content=raw, headers={"Authorization": f"Bearer {key}"})
    assert answer.status_code == 400 and answer.json()["error"]["code"] in (-32700, -32600)


def test_a_huge_message_is_refused(web, key):
    assert web.post("/mcp", content="x" * 70_000, headers={"Authorization": f"Bearer {key}"}).status_code == 413


# --- What it can learn -----------------------------------------------------------------------

def _own(repo, text):
    service = service_module.AssistantService(repo)
    service.log.apply(service.handle(text).change_set.set_id)


def test_no_amounts_and_weights_only_when_shared(web, key, repo):
    _own(repo, "I own 43 VWCE at 101.57 on 2024-03-15")
    repo.save_settings({"ai_share_portfolio_weights": "1"})  # that one is about InvestApp's own cloud AI
    share(web, profile=True, holdings=True)
    text, failed = use(web, key, "get_situation")
    found = json.loads(text)
    assert not failed and found["holdings"] == ["VWCE.DE"] and "weights" not in found and "profile" in found
    for figure in ("43", "101.57", "4,367", "7777", "7,777", "333", "[N", "to_invest", "portfolio_value"):
        assert figure not in text, figure
    share(web, holdings=True, weights=True)
    found = json.loads(use(web, key, "get_situation")[0])
    assert set(found) == {"holdings", "weights", "not_shared"}


def test_with_the_switches_off_it_learns_nothing_about_the_person(web, key, repo, monkeypatch):
    _own(repo, "I own 43 VWCE at 101.57 on 2024-03-15")
    everything_off = json.loads(use(web, key, "get_situation")[0])
    assert everything_off == {"not_shared": ["profile and limits", "what they own", "percentages"]}
    assert share(web, weights=True) == {"profile": False, "holdings": False, "weights": False}  # needs the names
    share(web, profile=True)
    assert set(json.loads(use(web, key, "get_situation")[0])) == {"profile", "limits", "not_shared"}


def test_an_asset_that_is_owned_looks_like_any_other(web, key, repo, monkeypatch):
    """Stored prices and ratings exist for what is followed, so they would tell."""
    _own(repo, "I own 43 VWCE at 101.57 on 2024-03-15")
    today = date.today()
    bars = [{"recorded_at": (today - timedelta(days=d)).isoformat(), "price": p} for d, p in ((92, 100.0), (0, 110.0))]
    monkeypatch.setattr(connection, "_prices", NS(fetch_historical_prices=lambda *a: bars))
    monkeypatch.setattr(AppRepository, "latest_decisions", lambda self, symbols, source: {
        "VWCE.DE": {"rating": "buy", "created_at": "2026-12-01"}})
    owned, other = (json.loads(use(web, key, "get_asset", symbol=s)[0]) for s in ("VWCE.DE", "VOW3.DE"))
    assert set(owned) - {"isin"} == set(other) - {"isin"}
    assert owned["returns"] == other["returns"] == {"3m": "10.0%", "1y": None, "3y": None}
    share(web, holdings=True)
    assert "investapp_rating" in json.loads(use(web, key, "get_asset", symbol="VWCE.DE")[0])


def test_copies_of_the_real_holdings_are_not_there(web, key, monkeypatch):
    books = {"own": False, "copy": True}
    monkeypatch.setattr(connection.agent, "portfolios", lambda: [
        {"portfolio": p, "name": p, "goal": "g"} for p in books])
    monkeypatch.setattr(connection.agent, "portfolio_overview", lambda p: {
        "portfolio": p, "name": p, "goal": "g", "copy_of_real_holdings": books[p], "cash_pct": 5.0, "result_pct": 1.0,
        "index_result_pct": 1.0, "companies": [], "positions": [{"symbol": "ENEL.MI", "weight_pct": 95.0, "gain_pct": 1.0}]})
    asked = []
    monkeypatch.setattr(connection.agent, "request_trade", lambda *a, **k: asked.append(k["portfolio"]) or {
        "status": "refused", "message": "The user has locked this asset."})
    trade = {"symbol": "ENEL.MI", "side": "sell", "size": "10%", "reason": "x"}

    def seen():
        return {p["id"]: p["holdings"] for p in json.loads(use(web, key, "get_practice")[0])["portfolios"]}
    assert set(seen()) == {"own"}
    assert use(web, key, "request_trade", portfolio="copy", **trade)[0] == use(
        web, key, "request_trade", portfolio="nope", **trade)[0]
    share(web, holdings=True)
    assert "95" not in str(seen()["copy"])
    share(web, holdings=True, weights=True)
    assert "95" in str(seen()["copy"])
    # A lock, the country or the brokers are not told either.
    text, failed = use(web, key, "request_trade", portfolio="own", **trade)
    assert not failed and "lock" not in text and "refused" not in text and asked == ["own"]


def test_a_figure_that_slips_through_is_withheld(web, key, monkeypatch):
    share(web, profile=True)
    monkeypatch.setattr(tools, "profile_view", lambda p: {"note": "has 7777 to invest"})
    assert use(web, key, "get_situation") == ("error: withheld, because it holds a figure of the person", True)


def test_looking_things_up(web, key):
    assert "IT0003128367" in use(web, key, "find_asset", query="Enel")[0]
    assert json.loads(use(web, key, "get_asset", symbol="ENEL.MI")[0])["name"] == "Enel S.p.A."
    assert use(web, key, "find_asset", wrong="x")[1] and use(web, key, "find_asset", query=5)[1]


def test_the_answer_to_a_request_says_nothing_about_the_records(web, key, repo):
    """Otherwise "sold 40", "sold 50" would find out how many there are."""
    _own(repo, "I own 43 VWCE at 101.57 on 2024-03-15")
    answers = {use(web, key, "request_change", command=c) for c in (
        "sold 42 VWCE", "sold 44 VWCE", "I own 43 VWCE at 101.57 on 2024-03-15", "sold 1 NOPE", "monthly budget 333")}
    assert len(answers) == 1 and not answers.pop()[1]


# --- Nothing happens without the person ------------------------------------------------------

def _waiting(web):
    return web.get("/api/assistant/upkeep").json()["requests"]


def test_a_request_waits_and_is_reviewed_at_every_level(web, key, repo, monkeypatch):
    monkeypatch.setattr(service_module.agent, "automation_level", lambda: 5)
    assert "not done until" in use(web, key, "request_change", command="watch  ENEL.MI")[0]
    use(web, key, "request_change", command="watch ENEL.MI")
    (request,) = _waiting(web)
    assert request["text"] == "watch ENEL.MI" and not repo.get_watchlist()
    reply = web.post(f"/api/assistant/requests/{request['id']}/review").json()
    assert reply["change_set"]["status"] == "proposed" and not repo.get_watchlist() and not _waiting(web)
    assert web.post(f"/api/assistant/requests/{request['id']}/review").status_code == 404
    web.post(f"/api/assistant/changes/{reply['change_set']['set_id']}/apply")
    assert [e.symbol for e in repo.get_watchlist()] == ["ENEL.MI"]
    assert ChangeLog(repo).recent()[0].source == "ai"


def test_answers_to_its_questions_keep_asking_first(web, key, repo, monkeypatch):
    monkeypatch.setattr(service_module.agent, "automation_level", lambda: 5)
    ask = {"text": "watch ENEL.MI", "ask": True}
    assert web.post("/api/assistant/message", json=ask).json()["change_set"]["status"] == "proposed"
    use(web, key, "request_change", command="remind me every month to invest")
    (request,) = _waiting(web)
    (choice,) = web.post(f"/api/assistant/requests/{request['id']}/review").json()["choices"]
    assert choice["confirms"] and not repo.list_reminders()
    assert web.post("/api/assistant/message", json={"text": choice["send"]}).json()["done"]


def test_it_cannot_raise_a_limit(web, key):
    use(web, key, "request_change", command="max 9% per stock")
    reply = web.post(f"/api/assistant/requests/{_waiting(web)[0]['id']}/review").json()
    assert reply["change_set"] is None and "Only you can raise a limit" in reply["text"]


@pytest.mark.parametrize("command", ["", "x" * 301, "undo", "pause trading", "help", "what do I own?", "bought 1.250 AAPL at 10"])
def test_other_requests_are_not_left(web, key, command):
    assert use(web, key, "request_change", command=command)[1] and not _waiting(web)


def test_dismissing_and_the_most_that_can_wait(web, key):
    for i in range(1, connection.MAX_WAITING + 1):
        assert not use(web, key, "request_change", command=f"monthly budget {i}")[1]
    assert "waiting already" in use(web, key, "request_change", command="monthly budget 99")[0]
    assert not use(web, key, "request_change", command="monthly budget 1")[1]  # waits already
    assert web.delete(f"/api/assistant/requests/{_waiting(web)[0]['id']}").status_code == 200
    assert not use(web, key, "request_change", command="monthly budget 99")[1]


def test_a_practice_trade_always_waits_and_is_sized_in_percent(eng, monkeypatch):  # noqa: F811
    for module in (service_module, tools):
        monkeypatch.setattr(module, "load_catalog", lambda: [TRADED])
    web, key = TestClient(create_app()), connection.create_key(AppRepository())
    portfolio = json.loads(use(web, key, "get_practice")[0])["portfolios"][0]["id"]
    trade = {"portfolio": portfolio, "symbol": "AAA.DE", "side": "buy", "reason": "It fits"}
    for size in ("55", "3 shares", "", "2% of 100"):
        assert use(web, key, "request_trade", size=size, **trade)[1], size
    assert eng.controls().level == 5 and use(web, key, "request_trade", size="2%", **trade)[0].startswith("Passed on")
    assert len(eng.state()["waiting"]) == 1


def test_requests_are_not_lost_with_old_proposals(web, key, repo):
    use(web, key, "request_change", command="watch ENEL.MI")
    with get_connection() as conn:
        conn.execute("UPDATE assistant_requests SET created_at = '2020-01-01T00:00:00+00:00'")
    repo.insert_assistant_changes("x", "request", [])
    assert len(_waiting(web)) == 1
