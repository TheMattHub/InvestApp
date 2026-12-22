"""One request in, one reply out: words for the person plus, when something would change, the list
of changes. Everything here runs locally."""
import re
from typing import Any

from pydantic import BaseModel, Field

from investapp.catalog import load_catalog
from investapp.models import AssetCandidate
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import commands
from investapp.services.assistant.assets import MAX_MATCHES, find_assets
from investapp.services.assistant.changes import (
    Change,
    ChangeConflict,
    ChangeLog,
    ChangeSet,
    InvalidChange,
    asset_change,
    cap_change,
    new_holding,
    new_row,
    profile_changes,
)
from investapp.services.assistant.setup import SetupAnswers, profile_values
from investapp.services.profile import REGION_OPTIONS, ProfileService
from investapp.storage import AppRepository

EXAMPLES = ["I own 10 VWCE at 110, bought in March 2024", "Watch Apple and Enel", "Less risk",
            "I can invest 300 a month"]
_RISKS = ["conservative", "balanced", "growth", "aggressive"]
_SLEEVES = {"global_equities": "shares", "bonds": "bonds", "cash_or_short_duration": "cash"}


class Choice(BaseModel):
    label: str
    send: str  # the full request to send when picked


class Reply(BaseModel):
    text: str
    change_set: ChangeSet | None = None
    choices: list[Choice] = Field(default_factory=list)
    show: str | None = None  # a page to open
    start_setup: bool = False


class _Ask(Exception):
    """The request needs one answer first."""

    def __init__(self, reply: Reply) -> None:
        super().__init__(reply.text)
        self.reply = reply


class AssistantService:
    def __init__(self, repo: AppRepository) -> None:
        self._repo = repo
        self._settings = AppSettingsService(repo)
        self.log = ChangeLog(repo, self._settings)

    def handle(self, text: str) -> Reply:
        text = text.strip()
        try:
            intent = commands.parse(text)
            if intent is None:
                return Reply(text="I didn't understand that. I read short requests like these:",
                             choices=[Choice(label=e, send=e) for e in EXAMPLES])
            return getattr(self, f"_do_{intent.kind}")(text, **intent.args)
        except _Ask as ask:
            return ask.reply
        except commands.AmbiguousNumber as exc:
            return Reply(text=f"How much is {exc.token}?", choices=[
                Choice(label=r, send=text.replace(exc.token, r, 1)) for r in exc.readings])
        except (commands.CommandError, InvalidChange, ChangeConflict) as exc:
            return Reply(text=str(exc))

    def run_setup(self, answers: SetupAnswers) -> Reply:
        wrong = answers.check()
        if wrong:
            raise InvalidChange(f"Please choose one of the answers for: {wrong}")
        stored = self._repo.get_profile()
        values = profile_values(answers, stored[0] if stored else None)
        reply = self._offer("Set up your profile", profile_changes(self._repo, values), "setup",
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

    def _offer(self, title: str, changes: list[Change], source: str = "request", note: str = "",
               unchanged: str = "Nothing to change: it is already like that.") -> Reply:
        found = self.log.propose(title, changes, source)
        if found is None:
            return Reply(text=unchanged)
        text = "Done. You can undo it." if found.status == "applied" else "Here is what would change."
        return Reply(text=f"{note} {text}".strip(), change_set=found)

    def _held(self) -> list[AssetCandidate]:
        """Followed assets as candidates, so that they are found even when no list knows them."""
        known = {a.symbol.upper(): a for a in load_catalog()}
        return [
            known.get(e.symbol.upper()) or AssetCandidate(
                asset_id=e.asset_id, symbol=e.symbol, name=e.name, asset_type="", regions=[],
                sectors=[], risk_level="balanced", notes="", price_currency=e.price_currency)
            for e in self._repo.get_watchlist()
        ]

    def _asset(self, text: str, phrase: str, held: bool = False) -> AssetCandidate:
        """The one asset the phrase means, or a question. Followed assets are tried first."""
        found = find_assets(phrase, self._held())
        if held and not found:
            raise _Ask(Reply(text=f"I don't find {phrase} among the assets you follow."))
        if len(found) != 1 and not held:
            found = find_assets(phrase, load_catalog()) or found
        if len(found) == 1:
            return found[0]
        if not found:
            raise _Ask(Reply(
                text=f"I don't find an asset called {phrase}. Try its ticker or its ISIN."))
        more = " There are more, so a fuller name helps." if len(found) > MAX_MATCHES else ""
        spot = re.compile(re.escape(phrase), re.IGNORECASE)
        raise _Ask(Reply(text=f"Which {phrase} do you mean?{more}", choices=[
            Choice(label=f"{a.symbol}, {a.name}", send=spot.sub(lambda _: a.symbol, text, count=1))
            for a in found[:MAX_MATCHES]]))

    def _holding(self, text: str, phrase: str) -> tuple[AssetCandidate, dict]:
        asset = self._asset(text, phrase, held=True)
        row = self._repo.get_asset_row(asset.symbol)
        if row is None or row["holding"] is None:
            raise _Ask(Reply(text=f"You watch {asset.symbol}, but it is not in your portfolio."))
        return asset, row

    # --- Requests ----------------------------------------------------------------------------

    def _do_help(self, text: str) -> Reply:
        return Reply(text="I can set up your profile, add or correct what you own, keep your watchlist "
                          "and change your limits. I never place trades. For example:",
                     choices=[Choice(label=e, send=e) for e in EXAMPLES])

    def _do_setup(self, text: str) -> Reply:
        return Reply(text="Let's go through a few questions.", start_setup=True)

    def _do_show(self, text: str, page: str) -> Reply:
        return Reply(text="", show=page)

    def _do_undo(self, text: str) -> Reply:
        last = next((c for c in self.log.recent() if c.status == "applied"), None)
        if last is None:
            return Reply(text="There is nothing to undo.")
        return Reply(text=f"Undone: {last.title}.", change_set=self.log.undo(last.set_id))

    def _do_profile(self, text: str, **values: Any) -> Reply:
        return self._offer("Update your profile", profile_changes(self._repo, values))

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

    def _do_exclude(self, text: str, tag: str) -> Reply:
        sector = self._tags().get(tag)
        if sector is None:
            return Reply(text=f"InvestApp's asset lists have no label for {tag}, so it can't leave that "
                              "out reliably. It can leave out sectors such as energy, financials or materials.")
        p = self._saved_or_default()
        if sector in p.excluded_sectors:
            return Reply(text=f"{sector.capitalize()} is already left out.")
        return self._do_profile(
            text, excluded_sectors=[*p.excluded_sectors, sector],
            preferred_sectors=[s for s in p.preferred_sectors if s != sector])

    def _do_allow(self, text: str, tag: str) -> Reply:
        p = self._saved_or_default()
        sector = self._tags().get(tag, tag)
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
        return self._offer("Change a limit", cap_change(self._repo, self._settings, key, value))

    def _do_watch(self, text: str, assets: list[str]) -> Reply:
        changes, known = [], []
        for phrase in assets:
            asset = self._asset(text, phrase)
            if self._repo.get_asset_row(asset.symbol) is not None:
                known.append(asset.symbol)
            elif asset.symbol not in {c.target for c in changes}:
                changes.append(asset_change(asset.symbol, asset.name, None, new_row(asset)))
        note = f"You already follow {', '.join(known)}." if known else ""
        return self._offer("Add to your watchlist", changes, note=note, unchanged=note)

    def _do_unwatch(self, text: str, assets: list[str]) -> Reply:
        changes = []
        for phrase in assets:
            asset = self._asset(text, phrase, held=True)
            row = self._repo.get_asset_row(asset.symbol)
            if row["holding"] is not None:
                return Reply(text=f"{asset.symbol} is in your portfolio. To take it out, "
                                  f"write “remove {asset.symbol}”.")
            changes.append(asset_change(asset.symbol, asset.name, row, None))
        return self._offer("Remove from your watchlist", changes)

    def _do_remove(self, text: str, asset: str) -> Reply:
        found = self._asset(text, asset, held=True)
        row = self._repo.get_asset_row(found.symbol)
        return self._offer(f"Remove {found.symbol}", [asset_change(found.symbol, found.name, row, None)])

    def _do_own(self, text: str, **args: Any) -> Reply:
        return self._put(text, adds=False, **args)

    def _do_buy(self, text: str, **args: Any) -> Reply:
        return self._put(text, adds=True, **args)

    def _put(self, text: str, adds: bool, asset: str, quantity: float, price: float | None,
             currency: str | None, date: str | None, day_assumed: bool) -> Reply:
        """Add a holding, or change one. Every quantity change goes through the functions below;
        a record of buys and sells can take their place."""
        if quantity <= 0:
            raise InvalidChange("The number of shares has to be above zero.")
        found = self._asset(text, asset)
        before = self._repo.get_asset_row(found.symbol)
        held = before["holding"] if before else None
        cur = currency or (before or {}).get("price_currency") or found.price_currency
        if held and price is not None and currency and currency != before["price_currency"]:
            raise InvalidChange(f"{found.symbol} is recorded in {before['price_currency']}. "
                                f"Give the price in {before['price_currency']}.")
        notes = []
        if held is None:
            holding = new_holding(found, quantity, date)
            row = {**(before or new_row(found)), "entry_price": price, "price_currency": cur,
                   "holding": holding}
            if price is None:
                notes.append("Without a purchase price, your return can't be shown.")
        else:
            row = _bought_more(before, quantity, price) if adds else _with_holding(
                before, quantity=quantity, purchase_date=date or held["purchase_date"])
            if not adds and price is not None:
                row["entry_price"] = price
            if adds and price is None and before["entry_price"] is not None:
                notes.append("No price given, so the average purchase price stays the same.")
        if date and day_assumed and (held is None or not adds):
            notes.append("You gave no day, so I used the 1st of the month.")
        title = f"{'Buy more' if held and adds else 'Correct' if held else 'Add'} {found.symbol}"
        changed = before is None or not _equal(before, row)
        return self._offer(title, [asset_change(found.symbol, found.name, before, row)] if changed else [],
                           note=" ".join(notes))

    def _do_sell(self, text: str, asset: str, quantity: float | None = None,
                 portion: float | None = None) -> Reply:
        found, before = self._holding(text, asset)
        have = before["holding"]["quantity"]
        sold = quantity if quantity is not None else have * portion
        if sold <= 0 or sold > have + 1e-9:
            raise InvalidChange(f"You have {have:g} shares of {found.symbol}, so you can't sell {sold:g}.")
        left = round(have - sold, 8)
        row = _with_holding(before, quantity=left) if left > 0 else None
        return self._offer(f"Sell {found.symbol}", [asset_change(found.symbol, found.name, before, row)],
                           note="This only updates your records. No order is placed.")

    def _do_correct(self, text: str, asset: str, quantity: float | None = None,
                    price: float | None = None, date: str | None = None) -> Reply:
        found, before = self._holding(text, asset)
        if quantity is not None and quantity <= 0:
            raise InvalidChange(f"To take it out, write “remove {found.symbol}”.")
        held = before["holding"]
        row = _with_holding(before, quantity=quantity or held["quantity"],
                            purchase_date=date or held["purchase_date"])
        if price is not None:
            row["entry_price"] = price
        return self._offer(f"Correct {found.symbol}", [] if _equal(before, row) else [
            asset_change(found.symbol, found.name, before, row)])


def _equal(a: dict, b: dict) -> bool:
    return a["entry_price"] == b["entry_price"] and a["price_currency"] == b["price_currency"] and all(
        (a["holding"] or {}).get(k) == b["holding"][k] for k in ("quantity", "purchase_date"))


def _with_holding(row: dict, **values: Any) -> dict:
    holding = {**row["holding"], **values}
    if holding["purchase_date"] != row["holding"]["purchase_date"]:
        holding |= {"entry_fx_rate": None, "entry_fx_date": None, "entry_fx_pair": None}
    return {**row, "holding": holding}


def _bought_more(row: dict, quantity: float, price: float | None) -> dict:
    """Adds shares; the purchase price becomes the average. The first purchase date is kept."""
    have, paid = row["holding"]["quantity"], row["entry_price"]
    out = _with_holding(row, quantity=round(have + quantity, 8))
    if price is not None and paid is not None:
        out["entry_price"] = round((have * paid + quantity * price) / (have + quantity), 6)
    return out
