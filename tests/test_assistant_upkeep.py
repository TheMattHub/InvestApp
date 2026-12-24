"""The check-up, reminders and the messages they send. Nothing here reaches a real channel."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from test_assistant import ASSETS, _asset

from investapp.app import create_app
from investapp.models import TransactionInput
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import checkup as checkup_module
from investapp.services.assistant import commands, reminders
from investapp.services.assistant import service as service_module
from investapp.services.assistant.masking import Vault
from investapp.services.assistant.tools import ToolBox
from investapp.services.notifications import NotificationService
from investapp.services.profile import ProfileService
from investapp.services.transactions import TransactionService
from investapp.storage import AppRepository, init_db

TODAY = date(2026, 12, 22)  # a Tuesday
LISTED = [*ASSETS, _asset("VWCE.MI", "Vanguard FTSE All-World UCITS ETF", isin="IE00BK5BQT80")]


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "upkeep.db"))
    for m in (service_module, checkup_module):
        monkeypatch.setattr(m, "load_catalog", lambda: LISTED)
    init_db()
    repo = AppRepository()
    _profile(repo)
    return repo


def _profile(repo, email=False, telegram=False, **values):
    p = ProfileService().default_profile()
    p = type(p).model_validate(p.model_dump() | values)
    prefs = p.notification_preferences.model_copy(
        update={"email_enabled": email, "telegram_enabled": telegram, "email_address": "alex@example.com"})
    repo.save_profile(p.model_copy(update={"notification_preferences": prefs}))


@pytest.fixture()
def sent(monkeypatch):
    """Messages handed to a channel; set .works to False to make every channel fail."""
    class Outbox(list):
        works = True
    out = Outbox()

    def deliver(self, profile, subject, body, kind):
        if not self._enabled_channels(profile):
            return None
        out.append((subject, body))
        return out.works
    monkeypatch.setattr(NotificationService, "deliver_text", deliver)
    return out


def _own(repo, *lines):
    service = service_module.AssistantService(repo)
    for line in lines:
        found = service.handle(line).change_set
        service.log.apply(found.set_id)


def _at(day, hour=9):
    return datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo("Europe/Rome"))


@pytest.mark.parametrize("text, what, due, repeat, day", [
    ("remind me to rebalance on 1 March 2027", "rebalance", "2027-03-01", None, 1),
    ("Remind me tomorrow to call the bank", "call the bank", "2026-12-23", None, 23),
    ("remind me in two weeks about the ETF costs", "the ETF costs", "2027-01-05", None, 5),
    ("remind me every month to invest", "invest", "2027-01-01", "month", 1),
    ("remind me to invest every month on the 25th", "invest", "2026-12-25", "month", 25),
    ("remind me on the 5th of every month to invest", "invest", "2027-01-05", "month", 5),
    ("remind me every Monday to read the news", "read the news", "2026-12-28", "week", 28),
    ("remind me on Tuesday to check Enel", "check Enel", "2026-12-29", None, 29),
    ("remind me yearly to download the tax report", "download the tax report", "2027-12-22", "year", 22),
    ("remind me next year to review my risk", "review my risk", "2027-01-01", None, 1),
])
def test_reminders_are_read(text, what, due, repeat, day) -> None:
    intent = commands.parse(text, TODAY)
    assert intent.kind == "remind"
    assert intent.args == {"what": what, "due": due, "repeat": repeat, "day": day}


@pytest.mark.parametrize("text, part", [
    ("remind me to rebalance", "When should I"), ("remind me tomorrow", "What should I"),
    ("remind me to rebalance on 1 March 2020", "passed"), ("remind me to pay on the 45th", "1 to 31"),
])
def test_unclear_reminders_are_asked(text, part) -> None:
    with pytest.raises(commands.CommandError, match=part):
        commands.parse(text, TODAY)


def test_the_31st_comes_back_after_a_short_month() -> None:
    due = date(2027, 1, 31)
    seen = []
    for _ in range(3):
        due = reminders.next_due(due, "month", 31, due)
        seen.append(due.isoformat())
    assert seen == ["2027-02-28", "2027-03-31", "2027-04-30"]
    assert reminders.next_due(date(2026, 1, 1), "month", 1, TODAY) == date(2027, 1, 1)  # app was off for a year


def test_a_due_reminder_is_sent_once_shown_in_the_app_and_moved(repo, sent) -> None:
    _profile(repo, email=True)
    repo.add_reminder("invest", "2026-12-22", "month", 22)
    repo.add_reminder("call the bank", "2026-12-20", None, 20)
    reminders.run_hourly(repo, _at(TODAY, 7))
    assert not sent  # too early
    reminders.run_hourly(repo, _at(TODAY))
    reminders.run_hourly(repo, _at(TODAY, 10))
    assert [b for s, b in sent if s == "InvestApp reminder"] == ["call the bank", "invest"]
    assert [(r["text"], r["due"]) for r in repo.list_reminders()] == [("invest", "2027-01-22")]
    assert sorted(a.message for a in repo.list_alerts()) == ["call the bank", "invest"]


def test_a_failed_send_is_tried_again_the_same_day_only(repo, sent) -> None:
    _profile(repo, telegram=True)
    sent.works = False
    repo.add_reminder("invest", "2026-12-22", None, 22)
    reminders.run_hourly(repo, _at(TODAY))
    assert repo.list_reminders() and len(repo.list_alerts()) == 1
    reminders.run_hourly(repo, _at(date(2026, 12, 23)))
    assert not repo.list_reminders() and len(repo.list_alerts()) == 1


def test_without_a_channel_the_reminder_still_shows_in_the_app(repo, sent) -> None:
    repo.add_reminder("invest", "2026-12-22", None, 22)
    reminders.run_hourly(repo, _at(TODAY))
    assert not sent and repo.list_alerts()[0].message == "invest" and not repo.list_reminders()


def test_the_checkup_finds_gaps_and_duplicates(repo) -> None:
    _own(repo, "I own 10 VWCE.DE", "I own 5 VWCE.MI at 100 on 2024-03-01")
    found = {f.key.split(":")[0]: f for f in checkup_module.check(repo)}
    assert {"no-price", "no-date", "no-quote", "twice"} <= set(found)
    assert found["no-price"].fill == "correct the price of VWCE.DE to "
    assert service_module.AssistantService(repo).handle(found["no-price"].fill + "110").change_set
    assert service_module.AssistantService(repo).handle(found["twice"].fill).change_set


def test_the_checkup_finds_limits_and_contradictions(repo) -> None:
    _profile(repo, risk_tolerance="aggressive", investment_horizon="short", monthly_budget=200,
             excluded_sectors=["utilities"])
    _own(repo, "I own 10 ENEL.MI at 6 on 2024-03-01", "I own 1 VWCE.DE at 100 on 2024-03-01")
    keys = {f.key.split(":")[0] for f in checkup_module.check(repo)}
    assert {"excluded", "no-reminder"} <= keys and keys & {"risk", "short-and-bold"}
    service_module.AssistantService(repo).handle("remind me every month to invest")
    assert "no-reminder" not in {f.key for f in checkup_module.check(repo)}


def test_a_position_over_the_limit_keeps_its_percentage_out_of_the_title(repo) -> None:
    from investapp.models import EnrichedHolding
    def held(symbol, value):
        return EnrichedHolding(entry_id=1, profile_id="default", symbol=symbol, asset_id=symbol, name=symbol, entry_price=1,
                               price_currency="EUR", notes="", added_at="", quantity=1, purchase_date=None, is_external=False,
                               asset_type="etf", regions=[], sectors=[], themes=[], current_price=1, current_value=value)
    found = checkup_module._limits(repo, [held("ENEL.MI", 90), held("VWCE.DE", 10)])
    assert found and found[0].key == "over:ENEL.MI"
    assert (found[0].page, found[0].tab) == ("portfolio", "limits")
    assert "%" in found[0].detail and not any(c.isdigit() for c in found[0].title)


def test_the_weekly_message_comes_once_and_only_for_something_new(repo, sent) -> None:
    _profile(repo, email=True)
    _own(repo, "I own 10 VWCE.DE at 100")
    reminders.run_hourly(repo, _at(TODAY))
    reminders.run_hourly(repo, _at(TODAY, 10))
    assert len(sent) == 1 and "purchase date is missing for VWCE.DE" in sent[0][1]
    assert not any(c.isdigit() for c in sent[0][1])  # no amounts leave the app


def test_the_weekly_message_can_be_turned_off(repo, sent) -> None:
    _profile(repo, email=True)
    _own(repo, "I own 10 VWCE.DE at 100")
    AppSettingsService(repo).save({"assistant_weekly_checkup": "0"})
    reminders.run_hourly(repo, _at(TODAY))
    assert not sent


def test_next_week_repeats_nothing(repo, sent) -> None:
    _profile(repo, email=True)
    _own(repo, "I own 10 VWCE.DE at 100")
    run = repo.start_job_run("assistant_checkup")
    repo.finish_job_run(run, "completed", {"keys": [f.key for f in checkup_module.check(repo)]})
    reminders.run_hourly(repo, _at(date(2027, 6, 1)))
    assert not sent
    assert repo.get_last_job_run("assistant_checkup").result["new"] == 0


def test_reminders_from_an_ai_that_read_the_web_or_from_speech_ask_first(repo) -> None:
    box = ToolBox(repo, Vault(), share_weights=False, outside_text=True)
    box.run("request_change", {"command": "remind me every month to invest"})
    assert not repo.list_reminders() and box.replies[0].choices[0].send == "remind me every month to invest"
    spoken = service_module.AssistantService(repo, spoken=True).handle("remind me every month to invest")
    assert not repo.list_reminders() and spoken.choices
    box = ToolBox(repo, Vault(), share_weights=False, outside_text=False)
    assert "Done" in box.run("request_change", {"command": "remind me every month to invest"})
    assert len(repo.list_reminders()) == 1


def test_a_channel_failure_or_none_is_told_apart(repo) -> None:
    _profile(repo)
    profile = repo.get_profile()[0]
    assert NotificationService(repo).deliver_text(profile, "s", "b", "reminder") is None
    _profile(repo, email=True)  # no mail server is set up
    assert NotificationService(repo).deliver_text(repo.get_profile()[0], "s", "b", "reminder") is False


def test_new_holdings_get_a_price_at_once(repo, monkeypatch) -> None:
    from investapp.routers import assistant as router
    asked = []
    monkeypatch.setattr(router, "ensure_price", asked.append)
    client = TestClient(create_app())
    found = client.post("/api/assistant/message", json={"text": "I own 10 VWCE.DE"}).json()["change_set"]
    assert not asked
    client.post(f"/api/assistant/changes/{found['set_id']}/apply")
    client.post(f"/api/assistant/changes/{found['set_id']}/undo")
    assert asked == ["VWCE.DE"]


def test_api(repo) -> None:
    client = TestClient(create_app())
    assert client.post("/api/assistant/message", json={"text": "remind me every month to invest"}).json()["done"]
    state = client.get("/api/assistant/upkeep").json()
    assert state["weekly"] and state["reminders"][0]["when"].endswith("then every month")
    assert client.delete(f"/api/assistant/reminders/{state['reminders'][0]['id']}").status_code == 200
    assert client.delete("/api/assistant/reminders/999").status_code == 404
    assert client.put("/api/assistant/weekly", json={"on": False}).json() == {"weekly": False}
    assert client.get("/api/assistant/upkeep").json()["weekly"] is False
    assert "order" in client.post("/api/assistant/message", json={"text": "check my records"}).json()["text"] \
        or client.post("/api/assistant/message", json={"text": "check my records"}).json()["choices"]


@pytest.mark.parametrize("text, words, every, number", [
    ("remove the reminder", [], False, None),
    ("ok now remove the reminedr, it was just a test", [], False, None),  # typed in a hurry
    ("delete my reminder to invest", ["invest"], False, None),
    ("cancel the monthly reminder", ["month"], False, None),
    ("Stop reminding me to call the bank.", ["call", "bank"], False, None),
    ("don't remind me to invest anymore", ["invest"], False, None),
    ("remove all my reminders", [], True, None),
    ("remove reminder #12", ["12"], False, 12),
])
def test_removing_a_reminder_is_read(text, words, every, number) -> None:
    assert commands.parse(text, TODAY) == commands.Intent("unremind", {"words": words, "every": every, "number": number})


def test_other_removals_are_still_about_assets() -> None:
    assert commands.parse("remove AAPL").kind == "remove"
    assert commands.parse("stop watching Enel").kind == "unwatch"
    assert commands.parse("stop trading").kind == "pause_trading"
    assert commands.parse("remove it") is None  # only a conversation can tell what "it" is


def test_a_reminder_is_removed_after_a_yes_and_undo_brings_it_back(repo) -> None:
    service = service_module.AssistantService(repo)
    assert service.handle("remove the reminder").text == "You have no reminders."
    service.handle("remind me every month to invest")
    before = repo.list_reminders()
    reply = service.handle("remove the reminder")
    assert reply.change_set.status == "proposed" and repo.list_reminders() == before
    service.log.apply(reply.change_set.set_id)
    assert not repo.list_reminders()
    service.handle("undo")
    assert repo.list_reminders() == before


def test_at_a_higher_level_a_reminder_goes_at_once(repo) -> None:
    from investapp.services.trading import controls
    controls.change({"level": 3}, None)
    service = service_module.AssistantService(repo)
    service.handle("remind me every month to invest")
    service.handle("remind me tomorrow to call the bank")
    assert service.handle("remove all my reminders").change_set.status == "applied" and not repo.list_reminders()
    service.handle("undo")
    assert len(repo.list_reminders()) == 2


def test_undo_after_setting_a_reminder_takes_back_the_reminder(repo) -> None:
    _own(repo, "I own 10 VWCE.DE at 100")
    service = service_module.AssistantService(repo)
    assert service.handle("remind me every month to invest").change_set.status == "applied"
    service.handle("undo")
    assert not repo.list_reminders() and repo.get_asset_row("VWCE.DE")["holding"]


def test_a_sent_reminder_can_still_be_undone_and_a_new_one_gets_its_own_number(repo) -> None:
    service = service_module.AssistantService(repo)
    found = service.handle("remind me every month to invest").change_set
    first = repo.list_reminders()[0]["reminder_id"]
    repo.move_reminder(first, "2031-02-01")  # as sending does
    service.log.undo(found.set_id)
    service.handle("remind me every month to invest")
    assert repo.list_reminders()[0]["reminder_id"] == first + 1


def test_with_several_reminders_it_asks_which_one(repo) -> None:
    service = service_module.AssistantService(repo)
    service.handle("remind me every month to invest")
    service.handle("remind me tomorrow to call the bank")
    assert service.handle("remove the reminder to invest").change_set.title == "Remove the reminder “Invest”"
    for text in ("remove the reminder", "remove the reminder about the dentist"):
        reply = service.handle(text)
        assert reply.change_set is None and len(reply.choices) == 2
    picked = service.handle(next(c.send for c in reply.choices if c.label.startswith("Call")))
    assert picked.change_set.title == "Remove the reminder “Call the bank”"
    assert "gone already" in service.handle("remove reminder #99").text


def _odd_titles():
    return {f.key: f.detail for f in checkup_module.check(AppRepository()) if f.key.startswith("odd-price")}


def _buy(symbol, price, currency="EUR", day="2025-02-03", kind="etf"):
    TransactionService().apply(add=[TransactionInput(
        kind="buy", symbol=symbol, name=symbol, asset_id=symbol.lower(), asset_type=kind, quantity=10,
        price=price, currency=currency, traded_at=day)])


def _close(repo, symbol, day, price, currency="EUR"):
    repo.bulk_save_price_snapshots([{"symbol": symbol, "recorded_at": day, "price": price, "price_currency": currency}])


def test_pence_recorded_as_pounds_are_pointed_out(repo) -> None:
    _close(repo, "BARC.L", "2025-02-04", 291, "GBp")
    _buy("BARC.L", 290, "GBP")
    assert "100 pence are 1 pound" in _odd_titles()["odd-price:BARC.L"]


def test_ordinary_prices_and_splits_are_not_pointed_out(repo) -> None:
    for symbol, close in (("ENEL.MI", 7.0), ("AAPL.US", 12.0)):
        _close(repo, symbol, "2025-02-03", close)
    _buy("ENEL.MI", 5.5)
    _buy("AAPL.US", 120)  # as paid that day; the closes count the ten-for-one split since
    assert "odd-price:AAPL.US" in _odd_titles()
    repo.save_splits("AAPL.US", {"2025-06-10": (10, 1)})
    assert _odd_titles() == {}


def test_a_bond_recorded_as_money_is_pointed_out(repo) -> None:
    from investapp.storage import get_connection
    isin = "IT0005508590"
    _buy(isin, 0.995, kind="bond")
    assert _odd_titles() == {}
    with get_connection() as db:  # as recorded before the app knew single bonds
        db.execute("UPDATE watchlist_entries SET entry_price = 99.5")
    assert "percent of its nominal value" in _odd_titles()[f"odd-price:{isin}"]
