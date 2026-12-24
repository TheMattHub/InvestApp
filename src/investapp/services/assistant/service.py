"""One request in, one reply out: words for the person plus, when something would change, the list
of changes. Everything here runs locally."""
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from investapp.catalog import load_catalog
from investapp.models import AssetCandidate
from investapp.services import exclusions, listings
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import checkup, commands, holding_changes, reminders
from investapp.services.assistant.assets import MAX_MATCHES, find_assets, similar_assets
from investapp.services.assistant.changes import (
    Change,
    ChangeConflict,
    ChangeLog,
    ChangeSet,
    InvalidChange,
    asset_change,
    cap_change,
    new_row,
    number_text,
    profile_changes,
)
from investapp.services.assistant.setup import SetupAnswers, profile_values
from investapp.services.profile import REGION_OPTIONS, ProfileService
from investapp.services.trading import agent
from investapp.storage import AppRepository

EXAMPLES = ["I own 10 VWCE at 110, bought in March 2024", "Watch Apple and Enel", "Less risk",
            "I can invest 300 a month"]
_REMINDERS_SHOWN = 10
_RISKS = ["conservative", "balanced", "growth", "aggressive"]
_SLEEVES = {"global_equities": "shares", "bonds": "bonds", "cash_or_short_duration": "cash"}


class Choice(BaseModel):
    label: str
    send: str  # the full request to send when picked
    confirms: bool = False  # picking it is the yes, so it is not asked about again


class Source(BaseModel):
    title: str
    url: str
    date: str = ""


class Reply(BaseModel):
    text: str
    change_set: ChangeSet | None = None
    choices: list[Choice] = Field(default_factory=list)
    show: str | None = None  # a page to open
    start_setup: bool = False
    start_import: bool = False
    open: str | None = None  # "trading": offer a button to that page
    done: bool = False  # something was set that is not a change to the records, such as a reminder
    sources: list[Source] = Field(default_factory=list)
    cost_usd: float | None = None  # set when an AI answered
    told: str | None = Field(default=None, exclude=True)  # what the AI may know of it, where the text says too much
    also: list["Reply"] = Field(default_factory=list)  # changes and questions that came up on the way


_STATUS = {"proposed": "not done yet, it waits for the person to press “Make this change” or “Cancel”",
           "applied": "done", "dismissed": "cancelled by the person, nothing was changed", "undone": "undone"}


def status_text(found: ChangeSet) -> str:
    """The title only: the lines hold the person's figures."""
    return f"{found.title}: {_STATUS[found.status]}."


def outcome(reply: Reply) -> str:
    """What came of a request, for the AI to know. Empty when there is nothing to tell."""
    if reply.told is not None:
        return reply.told
    if reply.done:
        return reply.text
    if reply.change_set:
        return status_text(reply.change_set)
    if reply.choices:
        buttons = f" with the button “{reply.choices[0].label}”" if reply.choices[0].confirms else " with buttons to choose from"
        return f"Not done yet. The app asks the person “{reply.text}”{buttons}, and waits for a press."
    return f"The app answered: {reply.text}" if reply.text else ""


class _Ask(Exception):
    """The request needs one answer first."""

    def __init__(self, reply: Reply) -> None:
        super().__init__(reply.text)
        self.reply = reply


class AssistantService:
    """`talk` answers what the rules don't understand. `from_ai` marks requests written by an AI: they
    may only tighten limits. `always_ask` holds back changes at every level. A `spoken` request
    always asks too, and says which asset it was understood as."""

    def __init__(self, repo: AppRepository, talk: Callable[[str], Reply] | None = None,
                 from_ai: bool = False, always_ask: bool = False,
                 spoken: bool = False) -> None:
        self._repo = repo
        self._talk = talk
        self._from_ai = from_ai
        self._always_ask = always_ask or spoken
        self._spoken = spoken
        self._understood: list[AssetCandidate] = []
        self._settings = AppSettingsService(repo)
        self.log = ChangeLog(repo, self._settings)

    def handle(self, text: str) -> Reply:
        text = commands.digits(text.strip())
        try:
            intent = commands.parse(text)
            if self._talk and (intent is None or text.endswith("?") or self._is_about_an_unknown_tag(intent)):
                if intent is None or intent.kind not in ("show", "help", "import", "remind", "unremind", "reminders", "checkup"):
                    return self._talk(text)
            if intent is None:
                meant = commands.without_slips(text)
                if meant and self._readable(meant):
                    return Reply(text="Did you mean this?", choices=[Choice(label=meant, send=meant)])
                return Reply(text="I didn't understand that. Without an AI I read only short requests like these. For "
                                  "questions and free conversation, choose an AI in Settings.",
                             choices=[Choice(label=e, send=e) for e in EXAMPLES])
            return getattr(self, f"_do_{intent.kind}")(text, **intent.args)
        except _Ask as ask:
            return ask.reply
        except commands.AmbiguousNumber as exc:
            return Reply(text=f"How much is {exc.token}?", choices=[
                Choice(label=r, send=text.replace(exc.token, r, 1)) for r in exc.readings])
        except (commands.CommandError, InvalidChange, ChangeConflict) as exc:
            return Reply(text=str(exc))

    @staticmethod
    def _readable(text: str) -> bool:
        try:
            return commands.parse(text) is not None
        except ValueError:  # understood, with something left to ask
            return True

    def _is_about_an_unknown_tag(self, intent: commands.Intent) -> bool:
        """"Avoid losing money in a crash" reads like "avoid energy" to the rules."""
        if intent.kind == "exclude" and self._several(intent.args["tag"]):
            return False
        return intent.kind in ("exclude", "allow", "prefer") and intent.args["tag"] not in self._tags() \
            and (intent.kind == "prefer" or exclusions.topic(intent.args["tag"]) is None) \
            and intent.args["tag"] not in {r.lower() for r in REGION_OPTIONS}

    def run_setup(self, answers: SetupAnswers) -> Reply:
        wrong = answers.check()
        if wrong:
            raise InvalidChange(f"Please choose one of the answers for: {wrong}")
        stored = self._repo.get_profile()
        values = profile_values(answers, stored[0] if stored else None)
        reply = self.offer("Set up your profile", profile_changes(self._repo, values), "setup",
                            unchanged="Your profile already matches these answers.")
        if reply.change_set:
            reply.text = f"{reply.text} {self._plan(reply.change_set)}"
        return reply

    def _plan(self, found: ChangeSet) -> str:
        """The mix that follows from the new answers, as the Dashboard will show it."""
        stored = self._repo.get_profile()
        profile = (stored[0] if stored else ProfileService().default_profile()).model_dump(mode="json")
        for c in found.changes:
            if c.kind == "new_profile":
                profile = c.after
            elif "." in c.target:
                head, tail = c.target.split(".")
                profile[head][tail] = c.after
            else:
                profile[c.target] = c.after
        fit = ProfileService().summarize_fit(type(ProfileService().default_profile()).model_validate(profile))
        mix = ", ".join(f"{s.target_weight}% {_SLEEVES.get(s.sleeve, s.sleeve)}" for s in fit.core_allocations)
        return f"With these answers the suggested mix is {mix}."

    # --- Shared steps ------------------------------------------------------------------------

    def offer(self, title: str, changes: list[Change], source: str = "request", note: str = "",
               unchanged: str = "Nothing to change: it is already like that.") -> Reply:
        found = self.log.propose(title, changes, "ai" if self._from_ai else source, self._always_ask)
        if found is None:
            return Reply(text=unchanged)
        text = "Done. You can undo it." if found.status == "applied" else "Here is what would change."
        reply = Reply(text=f"{note} {text}".strip(), change_set=found)
        if self._spoken and self._understood:
            names = "; ".join(f"{a.symbol}, {a.name}" + (f" (ISIN {a.isin})" if a.isin else "")
                              for a in self._understood)
            reply.text = f"I understood {names}. Please check the name. {reply.text}"
        return reply

    def followed(self) -> list[AssetCandidate]:
        """Followed assets as candidates, so that they are found even when no list knows them."""
        known = {a.symbol.upper(): a for a in load_catalog()}
        return [
            known.get(e.symbol.upper()) or AssetCandidate(
                asset_id=e.asset_id, symbol=e.symbol, name=e.name, asset_type="", regions=[],
                sectors=[], risk_level="balanced", notes="", price_currency=e.price_currency)
            for e in self._repo.get_watchlist()
        ]

    def as_followed(self, asset: AssetCandidate) -> AssetCandidate:
        """The asset under the ticker it is followed by. One saved long ago may be "AAPL" where the
        lists say "AAPL.US"; the record of buys and sells keeps the old ticker, so the change must too."""
        plain = asset.symbol.removesuffix(".US")
        if plain != asset.symbol and self._repo.get_asset_row(asset.symbol) is None \
                and self._repo.get_asset_row(plain) is not None:
            return asset.model_copy(update={"symbol": plain})
        return asset

    def _asset(self, text: str, phrase: str, held: bool = False) -> AssetCandidate:
        found = self.as_followed(self._match(text, phrase, held))
        self._understood.append(found)
        return found

    def _everywhere(self, phrase: str, followed: list[AssetCandidate]) -> list[AssetCandidate]:
        """The app's lists, then the wide list. A fund found under a foreign listing is offered with the
        one on the person's own exchange, unless the ticker says which one is meant."""
        found = find_assets(phrase, load_catalog()) or followed
        stored = self._repo.get_profile()
        home = listings.home_exchange(stored[0].country) if stored else None
        if not found:
            for words in listings.meanings(phrase):
                hits = listings.search(words, home=home, limit=200)
                if found := find_assets(words, [listings.candidate(h) for h in hits], best_first=True):
                    break
        if home is None or "." in phrase and len(found) == 1:
            return found

        def at_home(a: AssetCandidate) -> bool:
            return a.asset_type != "stock" and listings.suffix(a.symbol) == home

        for isin in dict.fromkeys(a.isin for a in found if a.isin and a.asset_type != "stock"):
            if not any(at_home(a) for a in found if a.isin == isin):
                found = found + [listings.candidate(h) for h in listings.by_isin(isin, home) if h["suffix"] == home]
        return sorted(found, key=lambda a: not at_home(a))

    def _match(self, text: str, phrase: str, held: bool) -> AssetCandidate:
        """The one asset the phrase means, or a question. Followed assets are tried first."""
        found = find_assets(phrase, self.followed())
        if held and not found:
            raise _Ask(Reply(text=f"I don't find {phrase} among the assets you follow."))
        if len(found) != 1 and not held:
            found = self._everywhere(phrase, found)
        if len(found) == 1:
            listings.adopt(self._repo, found[0].symbol)
            return found[0]
        spot = re.compile(re.escape(phrase), re.IGNORECASE)

        def choices(assets: list[AssetCandidate]) -> list[Choice]:
            return [Choice(label=f"{a.symbol}, {a.name}, {listings.exchange_name(a.symbol)}", send=spot.sub(lambda _: a.symbol, text, count=1))
                    for a in assets[:MAX_MATCHES]]

        if not found:
            close = similar_assets(phrase, load_catalog())
            if close:
                raise _Ask(Reply(text=f"I don't find {phrase}. Did you mean one of these?", choices=choices(close)))
            if self._talk:  # "that Italian utility": a description, not a name
                raise _Ask(self._talk(text))
            raise _Ask(Reply(
                text=f"I don't find an asset called {phrase}. Try its ticker or its ISIN."))
        more = " There are more, so a fuller name helps." if len(found) > MAX_MATCHES else ""
        raise _Ask(Reply(text=f"Which {phrase} do you mean?{more}", choices=choices(found)))

    def _holding(self, text: str, phrase: str) -> tuple[AssetCandidate, dict]:
        asset = self._asset(text, phrase, held=True)
        row = self._repo.get_asset_row(asset.symbol)
        if row is None or row["holding"] is None:
            raise _Ask(Reply(text=f"You watch {asset.symbol}, but it is not in your portfolio."))
        return asset, row

    # --- Requests ----------------------------------------------------------------------------

    def _do_help(self, text: str) -> Reply:
        return Reply(text="I can set up your profile, add or correct what you own, keep your watchlist "
                          "and change your limits. I can stop automatic trading. For example:", told="",
                     choices=[Choice(label=e, send=e) for e in EXAMPLES])

    def _do_thanks(self, text: str) -> Reply:
        return Reply(text="You're welcome.", told="")

    def _do_hint(self, text: str, about: str) -> Reply:
        return Reply(told="", text={
            "dividend": "I can't record dividends from here yet. On the Portfolio page, open the holding and press "
                        "Dividend. A broker's file with dividends can be imported too.",
            "price_alert": "I can't watch for a price yet. I can remind you on a day, for example: remind me every "
                           "month to check my portfolio.",
            "amount": "I record shares, not amounts of money. Tell me how many you got and at what price, for example: "
                      "I bought 4 VWCE at 125.",
        }[about])

    def _do_setup(self, text: str) -> Reply:
        return Reply(text="Let's go through a few questions.", start_setup=True)

    def _do_import(self, text: str) -> Reply:
        return Reply(text="", start_import=True)

    def _do_remind(self, text: str, what: str, due: str, repeat: str | None, day: int) -> Reply:
        what = what[0].upper() + what[1:]
        row = {"created_at": None, "text": what, "due": due, "repeat": repeat, "day": day}
        if self._always_ask:
            return Reply(text=f"Shall I remind you on {reminders.describe(row)}: {what}?",
                         choices=[Choice(label="Set this reminder", send=text, confirms=True)])
        if len(self._repo.list_reminders()) >= reminders.MAX_REMINDERS:
            raise InvalidChange(f"You have {reminders.MAX_REMINDERS} reminders already. Remove one first.")
        found = self.log.propose(f"Set the reminder “{what}”", [reminders.change(None, row)],
                                 "ai" if self._from_ai else "request")
        if found.status == "proposed":  # it touches no records, so it is set at every level, with Undo
            found = self.log.apply(found.set_id)
        where = "in the app and through your alerts" if self._has_channel() else \
            "in the app. For an email or Telegram message, turn one on under Notifications"
        return Reply(text=f"I will remind you on {reminders.describe(row)}: {what}. You will see it {where}.",
                     change_set=found, done=True)

    def _do_unremind(self, text: str, words: list[str], every: bool, number: int | None) -> Reply:
        rows = self._repo.list_reminders()
        if number is not None:
            found = [r for r in rows if r["reminder_id"] == number]
            if not found:
                return Reply(text="This reminder is gone already.")
        else:
            found = reminders.matching(rows, words)
        if not rows:
            return Reply(text="You have no reminders.")
        if len(found) == 1 or (found and every):
            return self.remove_reminders(found)
        shown = (found or rows)[:_REMINDERS_SHOWN]
        ask = "Which reminder do you mean?" if found else "I don't find that reminder. Is it one of these?"
        if len(found or rows) > len(shown):
            ask += " There are more, listed on this page under Reminders."
        return Reply(text=ask, choices=[
            Choice(label=f"{r['text']}, {reminders.describe(r)}", send=f"Remove reminder #{r['reminder_id']}")
            for r in shown])

    def remove_reminders(self, rows: list[dict]) -> Reply:
        title = f"Remove the reminder “{rows[0]['text']}”" if len(rows) == 1 else f"Remove {len(rows)} reminders"
        return self.offer(title, [reminders.change(r, None) for r in rows])

    def _has_channel(self) -> bool:
        prefs = self._saved_or_default().notification_preferences
        return prefs.email_enabled or prefs.telegram_enabled

    def _do_reminders(self, text: str) -> Reply:
        rows = self._repo.list_reminders()
        if not rows:
            return Reply(text="You have no reminders. For example: remind me every month to invest.")
        return Reply(text="\n".join(["Your reminders:", *(f"- {reminders.describe(r)}: {r['text']}" for r in rows)]))

    def _do_checkup(self, text: str) -> Reply:
        found = checkup.check(self._repo)
        if not found:
            return Reply(text="Everything looks in order.")
        return Reply(told="The app listed what its check-up found.",
                     text="\n".join(["This is worth a look:", *(f"- **{f.title}.** {f.detail}" for f in found)]),
                     choices=[Choice(label=f.action, send=f.send) for f in found if f.send][:MAX_MATCHES])

    def _do_pause_trading(self, text: str) -> Reply:
        agent.pause_trading("Asked for in the assistant.")
        if not agent.trading_status()["paused"]:
            return Reply(text="I could not pause trading. Use the button on the Automatic trading page.", open="trading")
        return Reply(text="Automatic trading is paused. Only you can start it again, on its page.", open="trading", done=True)

    def _do_show(self, text: str, page: str) -> Reply:
        return Reply(text="", show=page)

    def _do_undo(self, text: str) -> Reply:
        last = next((c for c in self.log.recent() if c.status == "applied"), None)
        if last is None:
            return Reply(text="There is nothing to undo.")
        return Reply(text=f"Undone: {last.title}.", change_set=self.log.undo(last.set_id))

    def _do_profile(self, text: str, **values: Any) -> Reply:
        return self.offer("Update your profile", profile_changes(self._repo, values))

    def _do_risk_step(self, text: str, step: int) -> Reply:
        stored = self._repo.get_profile()
        if stored is None:
            return Reply(text="First tell me a little about yourself.", start_setup=True)
        i = _RISKS.index(stored[0].risk_tolerance.value) + step
        if not 0 <= i < len(_RISKS):
            return Reply(text=f"Your risk level is already the {'highest' if step > 0 else 'lowest'} one.")
        return self._do_profile(text, risk_tolerance=_RISKS[i])

    def _tags(self) -> dict[str, str]:
        tags = {s.lower(): s for a in load_catalog() for s in a.sectors}
        tags |= {t.replace("-", " "): s for t, s in tags.items()}
        return tags | {"banks": "financials", "tech": "technology", "real estate": "real-estate",
                       "mining": "materials", "oil": "energy", "pharma": "healthcare"}

    def _several(self, tag: str) -> list[str]:
        """The sectors and topics in "weapons and gambling"; nothing unless each of several is known."""
        parts = [p.strip() for p in re.split(r",|\band\b", tag) if p.strip()]
        found = [exclusions.topic(p) or self._tags().get(p) for p in parts]
        return list(dict.fromkeys(found)) if len(parts) > 1 and all(found) else []

    def _do_exclude(self, text: str, tag: str) -> Reply:
        if several := self._several(tag):
            p = self._saved_or_default()
            return self._do_profile(text, excluded_sectors=list(dict.fromkeys([*p.excluded_sectors, *several])),
                                    preferred_sectors=[s for s in p.preferred_sectors if s not in several])
        topic = exclusions.topic(tag)
        sector = topic or self._tags().get(tag)
        if sector is None:
            return Reply(text=f"No data in InvestApp says which companies have to do with {tag}, so it can't leave "
                              "that out. It can leave out sectors such as energy or financials, and tobacco, "
                              "weapons, gambling, alcohol and fossil fuels.")
        p = self._saved_or_default()
        if sector in p.excluded_sectors:
            return Reply(text=f"{sector.capitalize()} is already left out.")
        reply = self._do_profile(
            text, excluded_sectors=[*p.excluded_sectors, sector],
            preferred_sectors=[s for s in p.preferred_sectors if s != sector])
        if topic:
            reply.text = f"{reply.text} {exclusions.HOW_TOPICS_WORK}"
        return reply

    def _do_allow(self, text: str, tag: str) -> Reply:
        p = self._saved_or_default()
        sector = exclusions.topic(tag) or self._tags().get(tag, tag)
        if sector not in p.excluded_sectors:
            return Reply(text=f"{tag.capitalize()} is not left out at the moment.")
        return self._do_profile(text, excluded_sectors=[s for s in p.excluded_sectors if s != sector])

    def _do_prefer(self, text: str, tag: str) -> Reply:
        p = self._saved_or_default()
        region = {r.lower(): r for r in REGION_OPTIONS}.get({"us": "united states", "usa": "united states",
                                                            "america": "united states"}.get(tag, tag))
        if region:
            return self._do_profile(text, preferred_regions=list(dict.fromkeys([*p.preferred_regions, region])))
        sector = self._tags().get(tag)
        if sector is None:
            return Reply(text=f"I don't know {tag} as a sector or region.")
        return self._do_profile(
            text, preferred_sectors=list(dict.fromkeys([*p.preferred_sectors, sector])),
            excluded_sectors=[s for s in p.excluded_sectors if s != sector])

    def _saved_or_default(self):
        stored = self._repo.get_profile()
        return stored[0] if stored else ProfileService().default_profile()

    def _do_cap(self, text: str, key: str, value: float) -> Reply:
        changes = cap_change(self._repo, self._settings, key, value)
        if self._from_ai and any(c.needs_ok for c in changes):
            raise InvalidChange("Only you can raise a limit. Type it yourself, for example “max 8% per stock”.")
        return self.offer("Change a limit", changes)

    def _do_watch(self, text: str, assets: list[str]) -> Reply:
        changes, known = [], []
        for phrase in assets:
            asset = self._asset(text, phrase)
            if self._repo.get_asset_row(asset.symbol) is not None:
                known.append(asset.symbol)
            elif asset.symbol not in {c.target for c in changes}:
                changes.append(asset_change(asset.symbol, asset.name, None, new_row(asset)))
        note = f"You already follow {', '.join(known)}." if known else ""
        return self.offer("Add to your watchlist", changes, note=note, unchanged=note)

    def _do_unwatch(self, text: str, assets: list[str]) -> Reply:
        changes = []
        for phrase in assets:
            asset = self._asset(text, phrase, held=True)
            row = self._repo.get_asset_row(asset.symbol)
            if row["holding"] is not None:
                return Reply(text=f"{asset.symbol} is in your portfolio. To take it out, "
                                  f"write “remove {asset.symbol}”.")
            changes.append(asset_change(asset.symbol, asset.name, row, None))
        return self.offer("Remove from your watchlist", changes)

    def _do_remove(self, text: str, asset: str) -> Reply:
        found = self._asset(text, asset, held=True)
        row = self._repo.get_asset_row(found.symbol)
        note = f"This also deletes its recorded buys and sells. If you sold it, write “sold all my {found.symbol}”." \
            if row["holding"] else ""
        return self.offer(f"Remove {found.symbol}", [holding_changes.remove(found, row)], note=note)

    def _do_own(self, text: str, **args: Any) -> Reply:
        return self._put(text, adds=False, **args)

    def _do_buy(self, text: str, **args: Any) -> Reply:
        return self._put(text, adds=True, **args)

    def _put(self, text: str, adds: bool, asset: str, quantity: float, price: float | None,
             currency: str | None, date: str | None, day_assumed: bool) -> Reply:
        """"I bought 10" records a buy; "I own 10" records the first one or corrects it."""
        if quantity <= 0:
            raise InvalidChange("The number of shares has to be above zero.")
        found = self._asset(text, asset)
        if price is not None and currency is None and found.price_currency in ("GBP", "GBp") \
                and listings.suffix(found.symbol) == "L":
            shown = re.search(rf"(?:\bat|@)\s*{commands._NUM}", text, re.IGNORECASE)
            if shown:  # London shows prices in pence, and nobody says so
                raise _Ask(Reply(text=f"London prices are usually in pence. Is {number_text(price)} in pence or in pounds?", choices=[
                    Choice(label=unit.capitalize(), send=f"{text[:shown.end()]} {unit}{text[shown.end():]}")
                    for unit in ("pence", "pounds")]))
        before = self._repo.get_asset_row(found.symbol)
        held = bool(before and before["holding"])
        notes = []
        if held and not adds:
            change = holding_changes.correct(found, before, quantity, price, currency, date)
        else:
            change = holding_changes.buy(found, before, quantity, price, currency, date)
            if price is None:
                notes.append("Without a purchase price, your return can't be shown.")
            if date is None and holding_changes.needs_a_date(found.symbol):
                notes.append("You gave no date, so I used today.")
        if date and day_assumed:
            notes.append("You gave no day, so I used the 1st of the month.")
        title = f"{'Buy more' if held and adds else 'Correct' if held else 'Add'} {found.symbol}"
        return self.offer(title, [change] if change else [], note=" ".join(notes) if change else "")

    def _do_sell(self, text: str, asset: str, quantity: float | None = None, portion: float | None = None,
                 price: float | None = None, currency: str | None = None, date: str | None = None,
                 day_assumed: bool = False) -> Reply:
        found, before = self._holding(text, asset)
        have = before["holding"]["quantity"]
        sold = quantity if quantity is not None else have if portion == 1 else round(have * portion, 8)
        if sold <= 0:
            raise InvalidChange("The number of shares has to be above zero.")
        change = holding_changes.sell(found, before, sold, price, currency, date)
        notes = ["This only updates your records. No order is placed."]
        if date is None:
            notes.append("You gave no date, so I used today.")
        elif day_assumed:
            notes.append("You gave no day, so I used the 1st of the month.")
        if price is None:
            notes.append("Without the sale price, the gain can't be shown.")
        return self.offer(f"Sell {found.symbol}", [change], note=" ".join(notes))

    def _do_correct(self, text: str, asset: str, quantity: float | None = None,
                    price: float | None = None, date: str | None = None) -> Reply:
        found, before = self._holding(text, asset)
        if quantity is not None and quantity <= 0:
            raise InvalidChange(f"To take it out, write “remove {found.symbol}”.")
        change = holding_changes.correct(found, before, quantity, price, day=date)
        return self.offer(f"Correct {found.symbol}", [change] if change else [])
