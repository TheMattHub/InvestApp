"""The assistant: plain requests, the change log with Undo, and the guided setup."""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from investapp.app import create_app
from investapp.models import AssetCandidate, TransactionInput
from investapp.services import caps
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import commands
from investapp.services.assistant import service as service_module
from investapp.services.assistant.assets import find_assets
from investapp.services.assistant.changes import (
    ChangeConflict,
    InvalidChange,
    day_text,
    profile_changes,
)
from investapp.services.assistant.holdings_import import Answers, HoldingsImport
from investapp.services.assistant.service import AssistantService
from investapp.services.assistant.setup import steps
from investapp.services.profile import ProfileService
from investapp.services.trading import controls as trading_controls
from investapp.services.transactions import TransactionService
from investapp.storage import AppRepository, get_connection, init_db


def _asset(symbol, name, isin=None, currency="EUR", sectors=("diversified",)):
    return AssetCandidate(asset_id=symbol.lower(), symbol=symbol, name=name, asset_type="etf",
                          regions=["Global"], sectors=list(sectors), risk_level="growth", notes="",
                          isin=isin, price_currency=currency)


ASSETS = [
    _asset("VWCE.DE", "Vanguard FTSE All-World UCITS ETF", isin="IE00BK5BQT80"),
    _asset("AAPL.US", "Apple Inc.", currency="USD", sectors=("technology",)),
    _asset("APLE.US", "Apple Hospitality REIT", currency="USD", sectors=("real-estate",)),
    _asset("SWDA.L", "iShares Core MSCI World", currency="USD"),
    _asset("XDWD.L", "Xtrackers MSCI World", currency="USD"),
    _asset("ENEL.MI", "Enel S.p.A.", sectors=("utilities",)),
]


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "assistant.db"))
    monkeypatch.setattr(service_module, "load_catalog", lambda: ASSETS)
    init_db()
    return AppRepository()


@pytest.fixture()
def assistant(repo):
    repo.save_profile(ProfileService().default_profile())
    return AssistantService(repo)


def _do(assistant, text):
    """Send a request and confirm the list it returns."""
    reply = assistant.handle(text)
    assert reply.change_set is not None, reply.text
    return assistant.log.apply(reply.change_set.set_id)


# --- Reading requests ------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "kind", "args"), [
    ("I own 40 shares of VWCE, bought at 100 in March 2024", "own",
     {"asset": "VWCE", "quantity": 40, "price": 100, "date": "2024-03-01", "day_assumed": True}),
    ("I have 40 VWCE", "own", {"asset": "VWCE", "quantity": 40, "price": None, "date": None}),
    ("add 2.5 Apple at $180.20 on 5 Jan 2025", "buy",
     {"asset": "Apple", "quantity": 2.5, "price": 180.2, "currency": "USD", "date": "2025-01-05"}),
    ("I've bought 10 more units of Enel @ 6,55 eur yesterday", "buy",
     {"asset": "Enel", "quantity": 10, "price": 6.55, "currency": "EUR", "date": "2025-06-30"}),
    ("sold half of my VWCE", "sell", {"asset": "VWCE", "portion": 0.5, "price": None, "date": None}),
    ("I sold 3 Apple at $200 today", "sell",
     {"asset": "Apple", "quantity": 3, "price": 200, "currency": "USD", "date": "2025-07-01"}),
    ("I have 10000 to invest", "profile", {"lump_sum_amount": 10000}),
    ("I can invest €1,250.50 a month.", "profile", {"monthly_budget": 1250.5}),
    ("Monthly budget 10k", "profile", {"monthly_budget": 10000}),
    ("less risk please", "risk_step", {"step": -1}),
    ("set my risk to growth", "profile", {"risk_tolerance": "growth"}),
    ("no more energy stocks", "exclude", {"tag": "energy"}),
    ("max 4% per stock", "cap", {"key": "single_stock", "value": 0.04}),
    ("watch Apple, Enel and SWDA", "watch", {"assets": ["Apple", "Enel", "SWDA"]}),
    ("add Enel to my watchlist", "watch", {"assets": ["Enel"]}),
    ("stop watching Enel", "unwatch", {"assets": ["Enel"]}),
    ("correct the price of VWCE to 101.5", "correct", {"asset": "VWCE", "price": 101.5}),
    ("change the purchase date of VWCE to 31/12/2024", "correct", {"date": "2024-12-31"}),
    ("remove VWCE from my portfolio", "remove", {"asset": "VWCE"}),
    ("undo that", "undo", {}),
    ("Set up my profile", "setup", {}),
    ("how am I doing?", "show", {"page": "portfolio"}),
])
def test_requests_are_read(text, kind, args) -> None:
    intent = commands.parse(text, today=date(2025, 7, 1))
    assert intent is not None and intent.kind == kind
    assert {k: intent.args[k] for k in args} == args


@pytest.mark.parametrize("text", [
    "what is the meaning of life", "I bought VWCE for 500", "sell", "buy some apple", "transfer 100 to Bob",
])
def test_unclear_requests_change_nothing(assistant, repo, text) -> None:
    reply = assistant.handle(text)
    assert reply.change_set is None and reply.text
    assert repo.get_watchlist() == []


def test_a_number_with_two_readings_is_asked_not_guessed(assistant) -> None:
    reply = assistant.handle("I own 1.250 VWCE")
    assert [c.send for c in reply.choices] == ["I own 1250 VWCE", "I own 1.25 VWCE"]
    assert reply.change_set is None
    assert commands.to_number("0.125") == 0.125
    assert commands.to_number("1.250.000") == 1_250_000


def test_future_and_impossible_dates_are_refused(assistant) -> None:
    assert "future" in assistant.handle("I own 1 VWCE at 100 on 2999-01-01").text
    assert "not a date" in assistant.handle("I own 1 VWCE at 100 on 31/02/2024").text


# --- Finding assets --------------------------------------------------------------------------

def test_assets_are_found_by_ticker_isin_and_name() -> None:
    def names(q):
        return [a.symbol for a in find_assets(q, ASSETS)]
    assert names("vwce") == ["VWCE.DE"] and names("IE00BK5BQT80") == ["VWCE.DE"]
    assert names("Apple") == ["AAPL.US"]  # the exact name wins over "Apple Hospitality"
    assert names("enel") == ["ENEL.MI"]
    assert set(names("msci world")) == {"SWDA.L", "XDWD.L"}
    assert names("nothing like it") == []


def test_several_matches_become_a_choice_that_can_be_sent(assistant) -> None:
    reply = assistant.handle("I own 5 MSCI World at 90")
    assert reply.change_set is None and len(reply.choices) == 2
    picked = _do(assistant, reply.choices[0].send)
    assert picked.changes[0].target in {"SWDA.L", "XDWD.L"}


# --- Change log ------------------------------------------------------------------------------

def test_nothing_changes_before_the_person_confirms(assistant, repo) -> None:
    reply = assistant.handle("I own 40 VWCE at 100 on 2024-03-15")
    assert reply.change_set.status == "proposed" and repo.get_watchlist() == []
    line = reply.change_set.changes[0].lines[0]
    assert line.after == "40 shares at 100 EUR, bought 15 Mar 2024"
    assistant.log.dismiss(reply.change_set.set_id)
    with pytest.raises(ChangeConflict):
        assistant.log.apply(reply.change_set.set_id)


def test_holding_life_cycle_and_undo_restores_every_step(assistant, repo) -> None:
    def row():
        r = repo.get_asset_row("VWCE.DE")
        return r and (r["holding"]["quantity"], r["entry_price"], r["holding"]["purchase_date"])

    done = [_do(assistant, "I own 40 VWCE at 100 on 2024-03-15")]
    assert row() == (40, 100, "2024-03-15")
    done.append(_do(assistant, "bought 10 VWCE at 110"))
    assert row() == (50, 102, "2024-03-15")  # average price, first date kept
    done.append(_do(assistant, "sold half my VWCE"))
    assert row() == (25, 102, "2024-03-15")
    done.append(_do(assistant, "remove VWCE"))
    assert row() is None
    for step, expected in zip(reversed(done), [(25, 102), (50, 102), (40, 100), None], strict=True):
        assistant.log.undo(step.set_id)
        assert (row() and row()[:2]) == expected


def test_undo_keeps_notes_tags_and_the_entry_exchange_rate(assistant, repo) -> None:
    _do(assistant, "I own 40 VWCE at 100 on 2024-03-15")
    trades = TransactionService()
    bought = trades.list(symbol="VWCE.DE")[0]
    trades.save_rates("default", "VWCE.DE", {bought.tx_id: (1.1, "2024-03-15")}, "USDEUR=X")
    with get_connection() as conn:
        conn.execute("UPDATE watchlist_entries SET notes = 'for later', added_at = '2024-03-16T10:00:00+00:00'")
    before = repo.get_asset_row("VWCE.DE")
    gone = _do(assistant, "remove VWCE")
    assistant.log.undo(gone.set_id)
    assert repo.get_asset_row("VWCE.DE") == before and before["holding"]["entry_fx_rate"] == 1.1
    assert trades.list(symbol="VWCE.DE")[0].tx_id == bought.tx_id


def _trades(symbol):
    return [(t.kind, t.quantity, t.price, t.traded_at) for t in reversed(TransactionService().list(symbol=symbol))]


def test_a_holding_saved_under_its_plain_ticker_is_the_one_changed(assistant, repo) -> None:
    TransactionService().apply(add=[TransactionInput(
        symbol="AAPL", kind="buy", quantity=3, price=100, currency="USD", traded_at="2026-01-05")])
    with get_connection() as conn:  # as an older version stored it
        for table in ("watchlist_entries", "transactions"):
            conn.execute(f"UPDATE {table} SET symbol = 'AAPL'")
    before = repo.get_asset_row("AAPL")
    done = _do(assistant, "bought 2 AAPL.US at 200 USD on 2026-02-05")
    assert done.changes[0].target == "AAPL" and done.changes[0].before["holding"]["quantity"] == 3
    assert repo.get_asset_row("AAPL")["holding"]["quantity"] == 5
    assert repo.get_asset_row("AAPL.US") is None
    assistant.log.undo(done.set_id)
    assert repo.get_asset_row("AAPL") == before
    listed = HoldingsImport(repo).run("4 AAPL.US at 100 USD", Answers())
    assert [q.key for q in listed.questions] == ["held"]


def test_requests_become_entries_in_the_record(assistant, repo) -> None:
    today = date.today().isoformat()
    _do(assistant, "I own 40 VWCE at 100 on 2024-03-15")
    _do(assistant, "I own 42 VWCE at 101")
    assert _trades("VWCE.DE") == [("buy", 42, 101, "2024-03-15")]  # corrected, not bought again
    _do(assistant, "bought 8 VWCE at 110")
    sold = _do(assistant, "sold 10 VWCE at 120")
    assert sold.changes[0].lines[1].after == f"Sold 10 at 120 EUR, {day_text(today)}"
    assert _trades("VWCE.DE")[1:] == [("buy", 8, 110, today), ("sell", 10, 120, today)]
    assistant.log.undo(sold.set_id)
    assert len(_trades("VWCE.DE")) == 2
    assert "several recorded" in assistant.handle("I own 60 VWCE").text
    assert "already like that" in assistant.handle("I own 50 VWCE").text
    assert "several recorded" in assistant.handle("correct the price of VWCE to 90").text


def test_a_sale_before_the_purchase_is_explained_when_asked(assistant) -> None:
    _do(assistant, "I own 40 VWCE at 100 on 2024-03-15")
    reply = assistant.handle("sold 5 VWCE at 90 on 2023-01-01")
    assert reply.change_set is None and "can't sell 5" in reply.text


def test_buying_more_without_a_price_asks_for_it(assistant, repo) -> None:
    _do(assistant, "I own 40 VWCE at 100")
    reply = assistant.handle("bought 10 VWCE")
    assert reply.change_set is None and "What did you pay" in reply.text


def test_an_asset_sold_completely_stays_watched_with_its_history(assistant, repo) -> None:
    _do(assistant, "watch VWCE")
    watched = repo.get_asset_row("VWCE.DE")
    bought = _do(assistant, "bought 4 VWCE at 100 on 2024-03-15")
    sold = _do(assistant, "sold all my VWCE at 130 on 2024-06-01")
    row = repo.get_asset_row("VWCE.DE")
    assert row["holding"] is None and row["entry_price"] == 130 and len(_trades("VWCE.DE")) == 2
    again = _do(assistant, "I own 3 VWCE at 90")
    assert repo.get_asset_row("VWCE.DE")["entry_price"] == 90
    for step in (again, sold, bought):
        assistant.log.undo(step.set_id)
    assert repo.get_asset_row("VWCE.DE") == watched and _trades("VWCE.DE") == []


def test_undo_stops_when_a_later_sale_needs_the_buy(assistant, repo) -> None:
    first = _do(assistant, "I own 40 VWCE at 100")
    _do(assistant, "sold 30 VWCE at 120")
    with pytest.raises(ChangeConflict, match="can't sell"):
        assistant.log.undo(first.set_id, force=True)
    assert repo.get_asset_row("VWCE.DE")["holding"]["quantity"] == 10
    assert assistant.log.get(first.set_id).status == "applied"


def test_undoing_a_watch_never_hides_a_holding(assistant, repo) -> None:
    watched = _do(assistant, "watch VWCE")
    _do(assistant, "bought 4 VWCE at 100")
    with pytest.raises(ChangeConflict, match="in your portfolio"):
        assistant.log.undo(watched.set_id, force=True)
    assert repo.get_asset_row("VWCE.DE")["holding"]["quantity"] == 4


def test_a_failure_after_the_record_was_written_takes_it_back(assistant, repo, monkeypatch) -> None:
    found = assistant.handle("I own 40 VWCE at 100").change_set

    def fail(*args, **kwargs):
        raise RuntimeError("disk full")
    monkeypatch.setattr(assistant.log._repo, "write_assistant_state", fail)
    with pytest.raises(RuntimeError):
        assistant.log.apply(found.set_id)
    assert _trades("VWCE.DE") == [] and repo.get_watchlist() == []


def test_a_list_is_refused_when_the_data_changed_since(assistant, repo) -> None:
    old = assistant.handle("I own 40 VWCE at 100").change_set
    _do(assistant, "I own 41 VWCE at 100")
    with pytest.raises(ChangeConflict):
        assistant.log.apply(old.set_id)
    assert repo.get_asset_row("VWCE.DE")["holding"]["quantity"] == 41


def test_undo_warns_before_overwriting_a_later_change(assistant, repo) -> None:
    first = _do(assistant, "I own 40 VWCE at 100")
    _do(assistant, "bought 10 VWCE at 100")
    with pytest.raises(ChangeConflict):
        assistant.log.undo(first.set_id)
    assistant.log.undo(first.set_id, force=True)
    assert repo.get_asset_row("VWCE.DE")["holding"]["quantity"] == 10  # the later buy is a fact of its own
    assert repo.get_profile() is not None


def test_failed_write_changes_nothing(assistant, repo, monkeypatch) -> None:
    found = assistant.handle("watch Apple and Enel").change_set
    broken = found.changes[1].after | {"name": None}  # NOT NULL column
    with pytest.raises(Exception):
        repo.write_assistant_state("default", found.set_id, "applied",
                                   {"AAPL.US": found.changes[0].after, "ENEL.MI": broken}, {}, changes=[])
    assert repo.get_watchlist() == [] and assistant.log.get(found.set_id).status == "proposed"


def test_undo_in_words_takes_the_latest_change(assistant, repo) -> None:
    _do(assistant, "watch Enel")
    _do(assistant, "less risk")
    assert repo.get_profile()[0].risk_tolerance.value == "conservative"
    assert "Update your profile" in assistant.handle("undo").text
    assert repo.get_profile()[0].risk_tolerance.value == "balanced"
    assistant.handle("undo")
    assert repo.get_watchlist() == []
    assert "nothing to undo" in assistant.handle("undo").text


def test_full_mode_applies_at_once_but_still_asks_for_what_is_risky(assistant, repo) -> None:
    trading_controls.change({"level": 3}, None)
    assert assistant.handle("I own 40 VWCE at 100").change_set.status == "applied"
    assert assistant.handle("max 4% per stock").change_set.status == "applied"
    for risky in ("remove VWCE", "sold all my VWCE", "max 8% per stock"):
        assert assistant.handle(risky).change_set.status == "proposed", risky
    assert repo.get_asset_row("VWCE.DE") is not None


def test_limits_stay_inside_the_outer_bound_and_can_be_undone(assistant, repo) -> None:
    settings = AppSettingsService(repo)
    assert "between 2.5% and 10%" in assistant.handle("max 50% per stock").text
    done = _do(assistant, "max 4% per stock")
    assert caps.current_caps(repo, settings)["single_stock"] == pytest.approx(0.04)
    assistant.log.undo(done.set_id)
    assert caps.current_caps(repo, settings)["single_stock"] == pytest.approx(0.05)


def test_fields_outside_the_list_cannot_be_changed(repo) -> None:
    for field in ("notification_preferences", "notification_preferences.email_address", "nonsense"):
        with pytest.raises(InvalidChange):
            profile_changes(repo, {field: "x"})
    with pytest.raises(InvalidChange):
        profile_changes(repo, {"risk_tolerance": "reckless"})


def test_wrong_requests_are_explained(assistant) -> None:
    _do(assistant, "I own 4 Apple at 180")
    assert "can't sell 5" in assistant.handle("sold 5 Apple").text
    assert "recorded in USD" in assistant.handle("bought 1 Apple at 100 EUR").text
    assert "in your portfolio" in assistant.handle("stop watching Apple").text
    assert "among the assets you follow" in assistant.handle("sold 1 Enel").text
    assert "can't leave that out" in assistant.handle("no palm oil").text
    assert "already like that" in assistant.handle("I own 4 Apple").text


def test_excluding_a_preferred_sector_moves_it(assistant, repo) -> None:
    _do(assistant, "prefer technology")
    _do(assistant, "no tech stocks")
    p = repo.get_profile()[0]
    assert p.excluded_sectors == ["technology"] and p.preferred_sectors == []


# --- Setup and API ---------------------------------------------------------------------------

ANSWERS = {
    "name": "Alex", "age": "25-34", "country": "Spain", "currency": "EUR", "lump_sum": 0,
    "monthly": 200, "savings": "4", "goals": ["wealth_growth", "income"], "horizon": "long",
    "reaction": "wait", "experience": "beginner", "regions": ["Europe"], "exclude": ["energy"],
    "likes": ["esg"],
}


@pytest.fixture()
def client(repo, monkeypatch):
    from investapp.routers import assistant as router
    runs = []
    monkeypatch.setattr(router, "refresh_ranking", lambda: runs.append(1))
    client = TestClient(create_app())
    client.runs = runs
    return client


def test_setup_creates_the_profile_and_undo_removes_it(client, repo) -> None:
    assert client.get("/api/assistant/").json()["has_profile"] is False
    reply = client.post("/api/assistant/setup", json=ANSWERS).json()
    assert "suggested mix is" in reply["text"] and repo.get_profile() is None
    set_id = reply["change_set"]["set_id"]
    assert client.post(f"/api/assistant/changes/{set_id}/apply").json()["status"] == "applied"
    p = repo.get_profile()[0]
    assert (p.display_name, p.monthly_budget, p.risk_tolerance.value) == ("Alex", 200, "growth")
    assert p.suitability_profile.needs_portfolio_income and p.suitability_profile.max_drawdown_comfort == 35
    assert client.runs == [1]
    assert client.post(f"/api/assistant/changes/{set_id}/undo").status_code == 200
    assert repo.get_profile() is None


def test_setup_again_starts_from_the_profile_and_keeps_details(client, repo) -> None:
    profile = ProfileService().default_profile().model_copy(update={"excluded_sectors": ["utilities"]})
    profile.suitability_profile.max_drawdown_comfort = 22
    repo.save_profile(profile)
    given = {q.id: q.value for step in steps(profile) for q in step.questions}
    assert client.post("/api/assistant/setup", json=given).json()["change_set"] is None
    reply = client.post("/api/assistant/setup", json=given | {"monthly": 50}).json()
    assert [c["target"] for c in reply["change_set"]["changes"]] == ["monthly_budget"]


def test_setup_can_leave_out_several_things_or_nothing(client, repo) -> None:
    taste = {q.id: q for q in steps(None)[-1].questions}
    assert {k: q.none for k, q in taste.items()} == {
        "regions": "No preference", "exclude": "Nothing", "likes": "No preference"}
    # A long list of choices was drawn as a dropdown: one choice only, and even that was never read.
    assert "if (!many && q.options.length > 8)" in client.get("/").text
    for exclude in (["energy", "tobacco", "weapons"], []):
        reply = client.post("/api/assistant/setup", json=ANSWERS | {"exclude": exclude}).json()
        client.post(f"/api/assistant/changes/{reply['change_set']['set_id']}/apply")
        assert repo.get_profile()[0].excluded_sectors == exclude


def test_api_refuses_bad_input(client) -> None:
    assert client.post("/api/assistant/setup", json=ANSWERS | {"reaction": "panic"}).status_code == 422
    assert client.post("/api/assistant/setup", json=ANSWERS | {"monthly": -1}).status_code == 422
    assert client.post("/api/assistant/changes/99/apply").status_code == 404
    assert client.post("/api/assistant/changes/99/explode").status_code == 404
    assert client.post("/api/assistant/message", json={"text": ""}).status_code == 422


def test_watchlist_changes_do_not_rank_again(client) -> None:
    set_id = client.post("/api/assistant/message", json={"text": "watch Enel"}).json()["change_set"]["set_id"]
    assert client.post(f"/api/assistant/changes/{set_id}/apply").status_code == 200
    assert client.post(f"/api/assistant/changes/{set_id}/apply").status_code == 409
    assert client.runs == []


def test_a_new_install_opens_on_the_setup_without_a_made_up_person(client, repo) -> None:
    html = client.get("/").text
    assert "Marco" not in html and "12000" not in html
    assert ": 'assistant');" in html and "Welcome to InvestApp" in html
    assert "Set up your profile first" in client.post("/dashboard/monitoring").text
    repo.save_profile(ProfileService().default_profile())
    assert ": 'dashboard');" in client.get("/").text


# --- Everyday wording ------------------------------------------------------------------------

def test_a_misspelt_request_is_offered_not_carried_out(assistant, repo) -> None:
    for typed, meant in (("whatch enel", "watch enel"), ("remnd me to invest tomorrow", "remind me to invest tomorrow")):
        reply = assistant.handle(typed)
        assert [c.send for c in reply.choices] == [meant] and reply.change_set is None
    assert repo.get_watchlist() == []
    assert commands.without_slips("WATC Enel") is None  # capitals may be a ticker


@pytest.mark.parametrize("text, words", [
    ("I received a dividend of 20 euro from enel", "record dividends"),
    ("Enel paid me a dividend of 12", "record dividends"),
    ("alert me when enel goes below 6", "watch for a price"),
    ("add 200 euro of VWCE", "not amounts of money"),
    ("thanks!", "welcome"),
    ("hi", "For example"),
    ("what is an etf?", "choose an AI in Settings"),
])
def test_what_it_cannot_do_is_said_plainly(assistant, repo, text, words) -> None:
    reply = assistant.handle(text)
    assert words in reply.text and reply.change_set is None and repo.get_watchlist() == []


def test_pages_and_greetings_are_read() -> None:
    assert commands.parse("open settings").args["page"] == "config"
    assert commands.parse("how much do I have?").args["page"] == "portfolio"
    assert commands.parse("Hello, watch Enel").args["assets"] == ["Enel"]


def test_several_things_to_leave_out_in_one_request(assistant, repo) -> None:
    _do(assistant, "leave out weapons and gambling")
    assert repo.get_profile()[0].excluded_sectors == ["weapons", "gambling"]


def test_a_london_price_without_a_currency_is_asked(assistant, monkeypatch) -> None:
    lloyds = _asset("LLOY.L", "Lloyds Banking Group plc", currency="GBP")
    monkeypatch.setattr(service_module, "load_catalog", lambda: [*ASSETS, lloyds])
    reply = assistant.handle("bought 20 LLOY.L at 55 on 2025-02-03")
    assert reply.change_set is None and [c.label for c in reply.choices] == ["Pence", "Pounds"]
    _do(assistant, reply.choices[0].send)
    entry = TransactionService().list("default", "LLOY.L")[0]
    assert (entry.price, entry.currency) == (55, "GBp")
