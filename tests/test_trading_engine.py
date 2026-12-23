"""Orders from request to log, on a temporary database with a fake market."""
import ast
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import investapp
from investapp.config import get_settings
from investapp.models import AssetCandidate
from investapp.services.trading import agent, controls, engine, ledger, practice
from investapp.services.trading.broker import BrokerRejected, SimulatedBroker
from investapp.services.trading.checkpoint import Price
from investapp.services.trading.engine import ApprovalError, TradingEngine
from investapp.services.true_returns import Closes
from investapp.storage import AppRepository, get_connection, init_db

PASSWORD = "correct horse"
LIMITS = dict(level=5, budget=1000, small_trade=100, max_trade=300, max_asset=500, max_day_value=600,
              max_day_trades=5, max_day_loss=50, max_total_loss=200)


class FakeMarket:
    def __init__(self):
        self.prices = {"AAA.DE": 10.0, "BBB.DE": 20.0, "CCC.DE": 5.0}
        self.age = timedelta(minutes=1)
        self.on_quotes = None
        self.paid, self.history = {}, {}

    def quotes(self, symbols):
        if self.on_quotes:
            self.on_quotes()
        return {s: Price(self.prices[s], "EUR", datetime.now(UTC) - self.age) for s in symbols if s in self.prices}

    def payouts(self, symbol, since, force=False):
        return self.paid.get(symbol, [])

    def closes(self, symbol, since):
        return self.history.get(symbol, Closes([], []))

    stored_closes = closes

    def fill_history(self, symbols):
        pass

    def last_close(self, symbol, today):
        return {"AAA.DE": 10.0, "BBB.DE": 20.0, "CCC.DE": 5.0}.get(symbol)

    def rates(self, to, currencies):
        return {c: 1.0 for c in currencies if c == to}

    def stored(self, symbols):
        return {s: (self.prices[s], "EUR") for s in symbols if s in self.prices}


@pytest.fixture()
def market():
    return FakeMarket()


@pytest.fixture()
def eng(monkeypatch, tmp_path, market):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "t.db"))
    get_settings.cache_clear()
    init_db()
    repo = AppRepository()
    for symbol, name in (("AAA.DE", "Alpha AG"), ("BBB.DE", "Beta SE"), ("CCC.DE", "Gamma SE")):
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO asset_catalog (asset_id, symbol, name, asset_type, isin, price_currency, source, "
                "data_quality, verified_at, active, created_at, updated_at) "
                "VALUES (?, ?, ?, 'stock', ?, 'EUR', 'curated', 'verified', 'x', 1, 'x', 'x')",
                (symbol.lower(), symbol, name, "DE" + symbol))
    monkeypatch.setattr(engine, "Market", lambda repo: market)
    e = TradingEngine(repo)
    controls.set_password(PASSWORD, None)
    practice.create(e, "Mine and yours", "", 5000, False, "both", None)
    controls.change(LIMITS, PASSWORD)
    return e


def _ask(e, request_id="r1", symbol="AAA.DE", side="buy", **size):
    return e.request(request_id, symbol, side, "because", size or {"amount": 200})


def _account(e):
    return e._broker.account(e.controls().accounts[0])


def _waiting(e):
    return e.state()["waiting"][0]


# ── Normal path ───────────────────────────────────────────────────────

def test_automatic_buy_then_sale_lands_in_account_and_log(eng):
    assert _ask(eng)["status"] == "filled"
    account = _account(eng)
    assert account.positions == {"AAA.DE": 20.0}
    assert account.cash == pytest.approx(5000 - 200 * 1.0005 - 1)
    assert _ask(eng, "r2", side="sell", percent_of_position=100)["status"] == "waiting"  # reversal within a day
    state = eng.state()
    assert [e["kind"] for e in state["log"]].count("filled") == 1
    assert state["accounts"][0]["tied_up"] == pytest.approx(200 * 1.0005 + 1)


def test_level_two_waits_for_the_user_and_rechecks_on_approval(eng, market):
    controls.change({"level": 2}, None)
    assert _ask(eng)["status"] == "waiting" and _account(eng).positions == {}
    order = _waiting(eng)
    assert order["review"]["name"] == "Alpha AG" and order["review"]["isin"] == "DEAAA.DE"
    with pytest.raises(ApprovalError, match="changed"):
        eng.approve(order["order_id"], "0" * 32)
    market.prices["AAA.DE"] = 10.5  # moved 5%: the user must see the new amount first
    with pytest.raises(ApprovalError, match="price moved"):
        eng.approve(order["order_id"], order["fingerprint"])
    with pytest.raises(ApprovalError, match="changed"):
        eng.approve(order["order_id"], order["fingerprint"])
    again = _waiting(eng)
    assert again["review"]["value"] == pytest.approx(210)
    assert eng.approve(order["order_id"], again["fingerprint"])["status"] == "filled"
    with pytest.raises(ApprovalError, match="no longer waiting"):
        eng.approve(order["order_id"], again["fingerprint"])
    assert _account(eng).positions == {"AAA.DE": 20.0}
    assert eng.state()["accounts"][0]["tied_up"] == 0  # the user's own purchase, not the budget's


def test_a_lock_added_after_the_request_stops_the_approval(eng):
    controls.change({"level": 2}, None)
    _ask(eng)
    order = _waiting(eng)
    eng.lock_asset("aaa.de")
    with pytest.raises(ApprovalError, match="locked"):
        eng.approve(order["order_id"], order["fingerprint"])
    assert _account(eng).positions == {}


def test_declined_and_expired_orders_cannot_be_approved(eng):
    controls.change({"level": 2}, None)
    _ask(eng)
    order = _waiting(eng)
    eng.decline(order["order_id"])
    with pytest.raises(ApprovalError):
        eng.approve(order["order_id"], order["fingerprint"])
    _ask(eng, "r2", "BBB.DE")
    order = _waiting(eng)
    with get_connection() as conn:
        conn.execute("UPDATE trading_orders SET created_at = '2020-01-01T00:00:00+00:00' WHERE request_id = 'r2'")
    with pytest.raises(ApprovalError, match="expired"):
        eng.approve(order["order_id"], order["fingerprint"])
    eng.check_now()
    assert eng.order(order["order_id"])["status"] == "expired"


# ── Repeated and simultaneous orders ──────────────────────────────────

def test_repeating_a_request_id_trades_once(eng):
    first = _ask(eng)
    assert _ask(eng) == first
    assert _ask(eng, symbol="BBB.DE")["code"] == "request_id_reused"
    assert _ask(eng, amount=250)["code"] == "request_id_reused"
    assert _ask(eng, "r2")["code"] == "repeat"
    assert _account(eng).positions == {"AAA.DE": 20.0}


def test_simultaneous_orders_cannot_break_the_limits_together(eng):
    barrier = threading.Barrier(8)
    results = []

    def go(n):
        barrier.wait()
        results.append(_ask(eng, f"r{n}", ["AAA.DE", "BBB.DE", "CCC.DE"][n % 3], amount=290))

    threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 8
    assert sum(r["status"] == "filled" for r in results) <= 2  # 600 a day
    book = eng._read(eng.controls().accounts[0])[2]
    assert book.day_value <= 600 and book.tied_up <= 1000
    with get_connection() as conn:
        assert len(ledger.read(conn)) > 0  # the chain survived the competition


def test_the_same_request_from_many_threads_trades_once(eng):
    threads = [threading.Thread(target=_ask, args=(eng,)) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert _account(eng).positions == {"AAA.DE": 20.0}


def test_two_approvals_at_once_trade_once(eng):
    controls.change({"level": 2}, None)
    _ask(eng)
    order = _waiting(eng)
    done = []

    def go():
        try:
            done.append(eng.approve(order["order_id"], order["fingerprint"])["status"])
        except ApprovalError:
            pass

    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(done) == 1 and _account(eng).positions == {"AAA.DE": 20.0}


def test_a_flood_of_requests_is_cut_off(eng):
    codes = [_ask(eng, f"r{n}", "NOPE")["code"] for n in range(61)]
    assert codes[59] == "unknown_asset" and codes[60] == "too_many_requests"


# ── Crashes and unclear answers ───────────────────────────────────────

class _Crash(BaseException):
    """Stands in for the process dying."""


def _age_sending(minutes):
    at = (datetime.now(UTC) - timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
    with get_connection() as conn:
        conn.execute("UPDATE trading_orders SET updated_at = ? WHERE status = 'sending'", (at,))


def test_crash_after_the_broker_filled_is_recorded_once(eng, monkeypatch):
    def die(*a):
        raise _Crash

    with monkeypatch.context() as m:
        m.setattr(TradingEngine, "_record", die)
        with pytest.raises(_Crash):
            _ask(eng)
    assert _ask(eng)["status"] == "sending"
    _age_sending(3)
    assert _ask(eng, "r2", "BBB.DE")["code"] == "order_unclear"  # nothing new until this is known
    eng.check_now()
    eng.check_now()
    assert _ask(eng)["status"] == "filled"
    assert _account(eng).positions == {"AAA.DE": 20.0}
    assert eng._read(eng.controls().accounts[0])[2].day_trades == 1


def test_crash_before_the_broker_got_it_is_never_sent_again(eng, monkeypatch):
    def die(*a):
        raise _Crash

    with monkeypatch.context() as m:
        m.setattr(SimulatedBroker, "place", die)
        with pytest.raises(_Crash):
            _ask(eng)
    _age_sending(3)
    eng.check_now()
    assert _ask(eng)["status"] == "sending"  # could still arrive as far as we know
    _age_sending(11)
    eng.check_now()
    assert _ask(eng)["status"] == "failed" and _account(eng).positions == {}


def test_the_broker_refuses_an_order_that_arrives_late(eng, monkeypatch):
    monkeypatch.setattr(engine, "_SEND_SECONDS", -5)  # as after the laptop slept
    assert _ask(eng)["status"] == "failed"
    assert _account(eng).positions == {}


def test_unclear_answer_pauses_trading(eng, monkeypatch):
    def down(*a):
        raise ConnectionError

    monkeypatch.setattr(SimulatedBroker, "place", down)
    monkeypatch.setattr(SimulatedBroker, "find", down)
    assert _ask(eng)["status"] == "sending"
    assert eng.controls().paused


def test_rejected_order_does_not_count(eng, monkeypatch):
    def reject(*a):
        raise BrokerRejected("No.")

    monkeypatch.setattr(SimulatedBroker, "place", reject)
    assert _ask(eng)["status"] == "failed"
    assert eng._read(eng.controls().accounts[0])[2].day_trades == 0


def test_settings_changed_during_the_price_lookup_are_respected(eng, market):
    def pause_once():
        market.on_quotes = None
        eng.pause("user", "now")

    market.on_quotes = pause_once
    assert _ask(eng)["code"] == "paused"


def test_pause_between_decision_and_sending_wins(eng, monkeypatch):
    real = TradingEngine._send

    def pause_first(self, order_id):
        self.pause("user", "now")
        real(self, order_id)

    monkeypatch.setattr(TradingEngine, "_send", pause_first)
    assert _ask(eng)["status"] == "cancelled" and _account(eng).positions == {}


def test_a_failing_lookup_refuses(eng, market):
    def boom():
        raise RuntimeError

    market.on_quotes = boom
    assert _ask(eng) == {"order_id": None, "status": "refused", "code": "check_failed",
                         "message": "The order could not be checked, so it was refused."}


# ── Losses and the pause ──────────────────────────────────────────────

def test_loss_cap_pauses_cancels_and_sells_nothing(eng, market):
    _ask(eng)
    _ask(eng, "r2", "BBB.DE", amount=400)  # waits: larger than one trade may be
    market.prices["AAA.DE"] = 7.5
    eng.check_now()
    c = eng.controls()
    assert c.paused and "loss cap" in c.pause_reason
    assert _account(eng).positions == {"AAA.DE": 20.0}
    assert [o["status"] for o in eng.state()["orders"]] == ["cancelled", "filled"]
    assert _ask(eng, "r3", "CCC.DE")["code"] == "paused"
    with pytest.raises(controls.PasswordNeeded):
        controls.change({"paused": False}, None, eng.results_now())
    controls.change({"paused": False}, PASSWORD, eng.results_now())
    eng.check_now()
    assert not eng.controls().paused  # the same loss does not count twice
    market.prices["AAA.DE"] = 4.5
    eng.check_now()
    assert eng.controls().paused


def test_loss_cap_is_also_checked_at_each_request(eng, market):
    _ask(eng)
    market.prices["AAA.DE"] = 7.5
    assert _ask(eng, "r2", "BBB.DE")["code"] == "loss_cap"
    assert eng.controls().paused


def test_missing_price_of_a_holding_stops_automation_but_does_not_pause(eng, market):
    _ask(eng)
    del market.prices["AAA.DE"]
    r = _ask(eng, "r2", "BBB.DE")
    assert r["status"] == "waiting" and r["code"] == "result_unknown"
    eng.check_now()
    assert not eng.controls().paused
    assert list(eng.results_now().values()) == [None]


# ── Only the user can loosen ──────────────────────────────────────────

@pytest.mark.parametrize("changes", [
    {"budget": 2000}, {"max_trade": 301}, {"max_day_trades": 6}, {"max_day_loss": 60}, {"locked_cash": 0},
    {"locks": []}, {"level": 5},
])
def test_loosening_needs_the_password(eng, changes):
    controls.change({"level": 4, "locked_cash": 100}, None)
    eng.lock_asset("BBB.DE")
    before = eng.controls()
    for wrong in (None, "", "guess"):
        with pytest.raises(controls.PasswordNeeded):
            controls.change(changes, wrong)
    assert eng.controls() == before
    controls.change(changes, PASSWORD)
    assert eng.controls() != before


def test_tightening_needs_none(eng):
    controls.change({"budget": 500, "level": 1, "locked_cash": 10, "locks": [{"kind": "type", "key": "etf"}]}, None)
    assert _ask(eng)["code"] == "advice_only"


def test_dropping_a_loss_cap_counts_as_loosening(eng):
    controls.change({"level": 3}, None)
    with pytest.raises(controls.PasswordNeeded):
        controls.change({"max_total_loss": 0}, None)


def test_automatic_levels_need_every_limit(eng):
    controls.change({"level": 3}, None)
    for key in ("budget", "max_trade", "max_asset", "max_day_value", "max_day_trades", "max_day_loss", "max_total_loss"):
        with pytest.raises(controls.ControlError):
            controls.change({"level": 5, key: 0}, PASSWORD)
    for bad in ({"budget": -1}, {"budget": float("nan")}, {"budget": float("inf")}, {"level": 9}, {"accounts": ["x"]},
                {"loss_from": -1e9}, {"locks": [{"kind": "type", "key": "gold"}]}):
        with pytest.raises(controls.ControlError):
            controls.change(bad, PASSWORD)


def test_password_guessing_is_slowed_and_the_right_one_then_waits(eng):
    for _ in range(10):
        with pytest.raises(controls.PasswordNeeded):
            controls.verify("wrong")
    with pytest.raises(controls.PasswordNeeded, match="Too many"):
        controls.verify(PASSWORD)


def test_password_change_needs_the_old_one(eng):
    with pytest.raises(controls.PasswordNeeded):
        controls.set_password("another one", "wrong")
    controls.set_password("another one", PASSWORD)
    controls.verify("another one")


def test_a_restored_backup_without_password_loses_automation(eng, tmp_path):
    from investapp.services import db_backup
    copy = tmp_path / "copy.db.gz"
    db_backup.write_copy(copy)
    import gzip
    plain = tmp_path / "copy.db"
    plain.write_bytes(gzip.decompress(copy.read_bytes()))
    conn = sqlite3.connect(plain)
    assert conn.execute("SELECT COUNT(*) FROM trading_secret").fetchone()[0] == 0
    conn.close()
    with get_connection() as own:
        own.execute("DELETE FROM trading_secret")
    controls.set_password("someone else", None)
    assert eng.controls().level == 3


# ── The log ───────────────────────────────────────────────────────────

def test_an_entry_written_during_a_read_is_no_false_alarm(eng):
    class Busy:
        """A connection beside which another one adds an entry before and after each statement."""

        def __init__(self, conn):
            self._conn = conn

        def execute(self, *args):
            self._write()
            rows = self._conn.execute(*args)
            self._write()
            return rows

        def _write(self):
            with ledger.exclusive() as other:
                ledger.append(other, "password", "user", {"first": False})

    with get_connection() as conn:
        before = len(ledger.read(conn))
        assert len(ledger.read(Busy(conn))) == before + 1
        assert len(ledger.read(conn)) == before + 2


def test_an_empty_log_is_fine_until_an_entry_was_ever_written(eng):
    with get_connection() as conn:
        conn.execute("DROP TRIGGER trading_log_no_delete")
        conn.execute("DELETE FROM trading_log")
        with pytest.raises(ledger.LedgerBroken, match="missing"):
            ledger.read(conn)
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'trading_log'")
        assert ledger.read(conn) == []


def test_the_log_refuses_edits(eng):
    for sql in ("UPDATE trading_log SET kind = 'x'", "DELETE FROM trading_log"):
        with pytest.raises(sqlite3.IntegrityError), get_connection() as conn:
            conn.execute(sql)


@pytest.mark.parametrize("sql", [
    "UPDATE trading_log SET payload_json = replace(payload_json, '\"budget\": 1000.0', '\"budget\": 9000.0')",
    "DELETE FROM trading_log WHERE seq = (SELECT MAX(seq) FROM trading_log)",
    "DELETE FROM trading_log WHERE seq = 2",
    "DELETE FROM trading_log",
])
def test_a_changed_log_stops_everything(eng, sql):
    with get_connection() as conn:
        conn.execute("DROP TRIGGER trading_log_no_update")
        conn.execute("DROP TRIGGER trading_log_no_delete")
        assert conn.execute(sql).rowcount
    assert _ask(eng)["code"] == "log_broken"
    assert agent.automation_level() == 1 and not agent.trading_status()["ready"]
    agent.pause_trading("x")
    assert eng.state()["log_ok"] is False
    with pytest.raises(ledger.LedgerBroken):
        controls.change({"level": 2}, PASSWORD)
    assert "kept as" in controls.reset()
    assert eng.controls().paused and eng.controls().level == 2 and not controls.has_password()
    init_db()
    with pytest.raises(sqlite3.IntegrityError), get_connection() as conn:
        conn.execute("DELETE FROM trading_log")


def test_command_line_reset_keeps_locks(eng):
    eng.lock_asset("BBB.DE")
    controls.reset()
    c = eng.controls()
    assert (c.level, c.paused, len(c.locks), c.budget) == (2, True, 1, 1000)


def test_nothing_in_the_request_path_reads_the_base_currency():
    # The account's currency was fixed when it was opened, so a new base currency cannot move the limits.
    assert "base_currency" not in Path(engine.__file__).read_text(encoding="utf-8")


# ── What the AI can reach ─────────────────────────────────────────────

def test_agent_trades_without_leaking_amounts(eng):
    r = agent.request_trade("a1", "AAA.DE", "buy", "Good\u202e <b>news</b>\n", percent_of_budget=20)
    assert r["status"] == "filled"
    assert set(r) == {"order_id", "status", "code", "message", "symbol", "side", "created_at", "portfolio"}
    assert not any(ch.isdigit() for ch in r["message"])
    assert agent.trade_status(r["order_id"]) == r and agent.trade_status("nope") is None
    assert agent.trading_status() == {"level": 5, "ready": True, "paused": False, "account": "simulated"}
    assert "\u202e" not in eng.state()["orders"][0]["reason"]
    agent.pause_trading("odd news")
    assert agent.request_trade("a2", "BBB.DE", "buy", "x", amount=10)["code"] == "paused"


@pytest.mark.parametrize("size", [
    {}, {"amount": 1, "quantity": 1}, {"amount": True}, {"amount": "all"}, {"amount": float("nan")},
    {"amount": float("inf")}, {"amount": 0}, {"quantity": -3}, {"amount": 10**400},
])
def test_agent_refuses_odd_sizes(eng, size):
    assert agent.request_trade("a1", "AAA.DE", "buy", "x", **size)["code"] == "bad_request"


def test_agent_offers_no_way_to_loosen():
    public = {n for n, v in vars(agent).items() if callable(v) and getattr(v, "__module__", "") == agent.__name__}
    assert public == set(agent.__all__) == {
        "automation_level", "due_reviews", "pause_trading", "portfolio_overview", "portfolios", "record_forecast",
        "request_trade", "save_review", "trade_status", "trading_status"}


def _imports(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {f"{node.module}.{a.name}" for a in node.names} | {node.module}
    return names


def test_only_the_trading_page_and_the_command_line_reach_the_user_only_part():
    root = Path(investapp.__file__).parent
    allowed = {"routers/trading.py", "manage.py", "app.py"}
    package = "investapp.services.trading"
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if rel in allowed or rel.startswith("services/trading/"):
            continue
        text = path.read_text(encoding="utf-8")
        used = {n for n in _imports(path) if n.startswith(package)}
        assert all(n == package or n.startswith(f"{package}.agent") for n in used), rel
        assert "routers.trading" not in text and "/api/trading" not in text, rel
        if rel not in ("storage.py", "services/db_backup.py"):
            for table in ("trading_log", "trading_orders", "trading_secret", "sim_accounts", "sim_positions", "practice_portfolios"):
                assert table not in text, f"{rel} touches {table}"
    assert "set_password" not in (root / "app.py").read_text() and "controls" not in (root / "app.py").read_text()


# ── The page's endpoints ──────────────────────────────────────────────

def test_endpoints(eng):
    from fastapi.testclient import TestClient

    from investapp.app import create_app
    client = TestClient(create_app())
    state = client.get("/api/trading/state").json()
    assert state["log_ok"] and state["has_password"] and "scrypt" not in str(state) and "$" not in str(state)
    loosen = {"changes": {"budget": 5000}}
    r = client.post("/api/trading/controls", json=loosen)
    assert r.status_code == 403 and r.json()["password_needed"]
    assert client.post("/api/trading/controls", json={**loosen, "password": PASSWORD}).json()["controls"]["budget"] == 5000
    evil = {"origin": "https://evil.example"}
    assert client.post("/api/trading/pause", headers=evil).status_code == 403
    assert client.post("/api/trading/locks", json={"symbol": "aaa.de"}).json()["controls"]["locks"] == [
        {"kind": "asset", "key": "AAA.DE", "name": "Alpha AG", "isin": "DEAAA.DE"}]
    assert client.post("/api/trading/pause").json()["controls"]["paused"] is True
    assert client.post("/api/trading/controls", json={"changes": {"paused": False}}).status_code == 403
    r = client.post("/api/trading/controls", json={"changes": {"paused": False}, "password": PASSWORD})
    assert r.json()["controls"]["paused"] is False
    assert client.post("/api/trading/controls", json={"changes": {"accounts": ["x"]}, "password": PASSWORD}).status_code == 422
    controls.change({"level": 2}, None)
    eng.request("w1", "BBB.DE", "buy", "<script>", {"amount": 100})
    order = client.get("/api/trading/state").json()["waiting"][0]
    url = f"/api/trading/orders/{order['order_id']}/approve"
    assert client.post(url, json={"fingerprint": "x"}).status_code == 409
    assert client.post(url, json={"fingerprint": order["fingerprint"]}).json()["orders"][0]["status"] == "filled"
    assert client.post("/api/trading/orders/nope/decline").status_code == 404
