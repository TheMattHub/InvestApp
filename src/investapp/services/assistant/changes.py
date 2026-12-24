"""Change sets: every change the assistant makes is proposed, applied, logged and undoable.

A set holds the exact state before and after, so what is applied is what was shown, and Undo
restores what was there. State is compared before each step: when something else changed it in
the meantime, the step stops instead of overwriting it. The log holds the person's figures; it
stays in the database and must never be put in an AI prompt.
"""
import logging
import threading
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from investapp.models import (
    AssetCandidate,
    Transaction,
    TransactionChange,
    TransactionInput,
    UserProfile,
)
from investapp.services import bonds, caps, exclusions, share_splits
from investapp.services.app_settings import AppSettingsService
from investapp.services.portfolio import record_entry_fx
from investapp.services.profile import ProfileService
from investapp.services.trading import agent
from investapp.services.transactions import TransactionError, TransactionService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

MODE_ASK, MODE_FULL = "ask", "full"
RECORDS_AT_ONCE = 3  # automation level
FX_AT_ONCE = 3  # above this many assets the entry exchange rates are left to the backfill

# Profile fields the assistant may change. Fail-closed: where alerts are sent is not here, so no
# request can redirect them.
PROFILE_LABELS: dict[str, str] = {
    "display_name": "Name",
    "age_range": "Age",
    "country": "Country",
    "base_currency": "Currency",
    "trading_style": "Trading style",
    "lump_sum_amount": "To invest now",
    "monthly_budget": "To invest each month",
    "risk_tolerance": "Risk",
    "investment_horizon": "Horizon",
    "objectives": "Goals",
    "preferred_regions": "Preferred regions",
    "preferred_sectors": "Preferred sectors",
    "excluded_sectors": "Left out",
    "preferred_assets": "Kinds of asset",
    "trading_platforms": "Brokers",
    "max_ter_pct": "Highest yearly cost",
    "dividend_preference": "Prefers dividends",
    "esg_preference": "Prefers sustainable (ESG)",
    "suitability_profile.investing_experience": "Experience",
    "suitability_profile.income_stability": "Income",
    "suitability_profile.emergency_fund_months": "Emergency savings",
    "suitability_profile.liquidity_need": "Need for cash",
    "suitability_profile.max_drawdown_comfort": "Largest fall you accept",
    "suitability_profile.needs_portfolio_income": "Needs income from it",
}
_CAP_LABELS = {
    "single_stock": "Most in one company", "sector_fund": "Most in one sector fund",
    "sector": "Most in one sector", "region": "Most in one region",
}
# Filled in later by the exchange-rate job, so a difference there is not someone's edit.
_DERIVED_KEYS = frozenset({"entry_fx_rate", "entry_fx_date", "entry_fx_pair", "added_at"})


class ChangeNotFound(LookupError):
    pass


class ChangeConflict(ValueError):
    """The set can't be applied or undone: it is not open, or the data changed since."""


class InvalidChange(ValueError):
    """The requested value is not allowed. The message is shown to the person."""


class Line(BaseModel):
    """One row of the list the person sees."""
    label: str
    before: str = ""
    after: str = ""


class Trade(BaseModel):
    """What an asset change writes in the record of buys and sells."""
    add: list[TransactionInput] = Field(default_factory=list)
    correct: dict[int, TransactionInput] = Field(default_factory=dict)
    delete: list[int] = Field(default_factory=list)  # entries that a broker's file replaces
    forget: bool = False  # delete all its entries, as if it had never been owned


class Change(BaseModel):
    kind: Literal["new_profile", "profile", "asset", "cap", "reminder"]
    target: str  # profile field, symbol, cap key or reminder id (empty until a new one is set)
    before: Any = None
    after: Any = None
    trade: Trade | None = None  # asset only; without it the change is about the watchlist
    needs_ok: bool = False  # asks at every level
    lines: list[Line] = Field(default_factory=list)


class ChangeSet(BaseModel):
    set_id: int
    created_at: str
    source: str
    title: str
    status: Literal["proposed", "applied", "dismissed", "undone"]
    changes: list[Change]


# --- Text for the list -----------------------------------------------------------------------

def number_text(value: float) -> str:
    return f"{value:,.4f}".rstrip("0").rstrip(".")


def day_text(iso: str) -> str:
    """An ISO date as "1 Mar 2024"; anything else as it is."""
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    return f"{d.day} {d:%b %Y}"


def _show(field: str, value: Any, currency: str) -> str:
    if value is None:
        return "No limit" if field == "max_ter_pct" else ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(str(v).replace("_", " ") for v in value) or "None"
    if field in ("lump_sum_amount", "monthly_budget"):
        return f"{number_text(value)} {currency}"
    if field.endswith("max_drawdown_comfort") or field == "max_ter_pct":
        return f"{number_text(value)}%"
    if field.endswith("emergency_fund_months"):
        return f"{value} months"
    text = str(value)
    return text if field in ("display_name", "country", "base_currency") \
        else text.replace("_", " ").capitalize()


def _asset_line(symbol: str, row: dict | None) -> str:
    if row is None:
        return "Not followed"
    holding = row["holding"]
    if holding is None:
        return "Watching"
    kind = holding["asset_type"] or "other"
    text = f"{number_text(holding['quantity'])} {'nominal' if bonds.in_percent(symbol, kind) else 'shares'}"
    if row["entry_price"] is not None:
        text += f" at {bonds.price_text(symbol, row['entry_price'], row['price_currency'], kind)}"
    if holding["purchase_date"]:
        text += f", bought {day_text(holding['purchase_date'])}"
    return text


# --- Building changes ------------------------------------------------------------------------

def _get(profile: dict, path: str) -> Any:
    head, _, tail = path.partition(".")
    return profile[head][tail] if tail else profile[head]


def _with(profile: dict, values: dict[str, Any]) -> dict:
    out = {**profile, "suitability_profile": {**profile["suitability_profile"]}}
    for path, value in values.items():
        head, _, tail = path.partition(".")
        if tail:
            out[head][tail] = value
        else:
            out[head] = value
    return out


def profile_changes(repo: AppRepository, values: dict[str, Any]) -> list[Change]:
    """Changes that set `values` ({field path: value}) on the profile; equal values are left out.
    With no saved profile yet, one change creates it on top of the neutral starter profile."""
    unknown = set(values) - set(PROFILE_LABELS)
    if unknown:
        raise InvalidChange(f"The assistant can't change {', '.join(sorted(unknown))}.")
    stored = repo.get_profile()
    current = (stored[0] if stored else ProfileService().default_profile()).model_dump(mode="json")
    try:
        new = UserProfile.model_validate(_with(current, values)).model_dump(mode="json")
    except ValidationError as exc:
        field = ".".join(str(p) for p in exc.errors()[0]["loc"])
        raise InvalidChange(
            f"That value does not work for: {PROFILE_LABELS.get(field, field)}.") from exc
    old_cur, new_cur = current["base_currency"], new["base_currency"]
    if stored is None:
        lines = [Line(label=PROFILE_LABELS[f], after=_show(f, _get(new, f), new_cur)) for f in values]
        return [Change(kind="new_profile", target="profile", after=new, lines=lines)]
    return [
        Change(kind="profile", target=f, before=_get(current, f), after=_get(new, f),
               lines=[Line(label=PROFILE_LABELS[f], before=_show(f, _get(current, f), old_cur),
                           after=_show(f, _get(new, f), new_cur))])
        for f in values if _get(current, f) != _get(new, f)
    ]


def asset_change(symbol: str, name: str, before: dict | None, after: dict | None,
                 trade: Trade | None = None) -> Change:
    loses_holding = bool(before and before["holding"]) and not (after and after["holding"])
    return Change(
        kind="asset", target=symbol, before=before, after=after, trade=trade, needs_ok=loses_holding,
        lines=[Line(label=f"{symbol}, {name}", before=_asset_line(symbol, before), after=_asset_line(symbol, after))])


def new_row(asset: AssetCandidate) -> dict:
    return {
        "asset_id": asset.asset_id, "name": asset.name, "entry_price": None,
        "price_currency": asset.price_currency, "notes": "", "added_at": None, "holding": None,
    }


def cap_change(repo: AppRepository, settings: AppSettingsService, key: str, value: float) -> list[Change]:
    """Set a generic cap (a fraction). Refuses values the caps would not keep."""
    current = caps.current_caps(repo, settings)[key]
    kept = caps.clamp_cap(key, value, caps.outer_bounds(settings))
    if abs(kept - value) > 1e-9:
        low = caps.clamp_cap(key, 0.0, caps.outer_bounds(settings))
        high = caps.clamp_cap(key, 1.0, caps.outer_bounds(settings))
        raise InvalidChange(
            f"{_CAP_LABELS[key]} can be set between {number_text(low * 100)}% and {number_text(high * 100)}%. "
            "The upper limit is yours to move, on the Portfolio page.")
    if abs(value - current) < 1e-9:
        return []
    return [Change(kind="cap", target=key, before=current, after=value, needs_ok=value > current,
                   lines=[Line(label=_CAP_LABELS[key], before=f"{number_text(current * 100)}%",
                               after=f"{number_text(value * 100)}%")])]


# --- The log ---------------------------------------------------------------------------------

_lock = threading.Lock()  # one apply or undo at a time, so compare-then-write holds


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return all(_same(a.get(k), b.get(k)) for k in (a.keys() | b.keys()) - _DERIVED_KEYS)
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(a - b) < 1e-9
    return a == b


class ChangeLog:
    def __init__(self, repo: AppRepository, settings: AppSettingsService | None = None) -> None:
        self._repo = repo
        self._settings = settings or AppSettingsService(repo)

    def mode(self) -> str:
        """Follows the one automation level of the app: from level 3 on, records change at once."""
        return MODE_FULL if agent.automation_level() >= RECORDS_AT_ONCE else MODE_ASK

    def had_full_mode(self) -> bool:
        """"Do it at once" was chosen before the level replaced that switch, and the level asks first."""
        return self._settings.get("assistant_mode") == MODE_FULL and self.mode() == MODE_ASK

    def propose(self, title: str, changes: list[Change], source: str,
                always_ask: bool = False) -> ChangeSet | None:
        """Log the list as proposed; from level 3 on also apply it, unless a change always asks.
        None when there is nothing to change."""
        if not changes:
            return None
        set_id = self._repo.insert_assistant_changes(
            title, source, [c.model_dump(mode="json") for c in changes])
        if self.mode() == MODE_FULL and not always_ask and not any(c.needs_ok for c in changes):
            return self.apply(set_id)
        return self.get(set_id)

    def get(self, set_id: int) -> ChangeSet:
        row = self._repo.get_assistant_changes(set_id)
        if row is None:
            raise ChangeNotFound(f"No change {set_id}")
        return ChangeSet.model_validate(row)

    def recent(self, limit: int = 20) -> list[ChangeSet]:
        return [ChangeSet.model_validate(r) for r in self._repo.list_assistant_changes(limit)]

    def apply(self, set_id: int) -> ChangeSet:
        with _lock:
            found = self._open(set_id, "proposed", "This list was already handled.")
            if not all(self._is_at(c, c.before) for c in found.changes):
                raise ChangeConflict(
                    "Something changed since this list was made. Ask again to get a fresh one.")
            self._write(found, "applied")
        return self.get(set_id)

    def dismiss(self, set_id: int) -> ChangeSet:
        with _lock:
            self._open(set_id, "proposed", "This list was already handled.")
            self._repo.set_assistant_status(set_id, "dismissed")
        return self.get(set_id)

    def undo(self, set_id: int, force: bool = False) -> ChangeSet:
        """Put the earlier values back. When one was changed again since, `force` is needed."""
        with _lock:
            found = self._open(set_id, "applied", "This change is not in effect, so there is nothing to undo.")
            if not force and not all(self._is_at(c, c.after) for c in found.changes):
                raise ChangeConflict("Some of this was changed again afterwards. "
                                     "Undoing it now can also overwrite the later change.")
            self._write(found, "undone")
        return self.get(set_id)

    def _open(self, set_id: int, status: str, message: str) -> ChangeSet:
        found = self.get(set_id)
        if found.status != status:
            raise ChangeConflict(message)
        return found

    def _is_at(self, change: Change, state: Any) -> bool:
        if change.kind == "asset":
            return _same(self._repo.get_asset_row(change.target), state)
        if change.kind == "cap":
            return _same(caps.current_caps(self._repo, self._settings)[change.target], state)
        if change.kind == "reminder":  # its date moves by itself each time it is sent
            now = self._reminder(change.target)
            return now is state if now is None or state is None else \
                all(now[k] == state[k] for k in ("text", "repeat", "day"))
        stored = self._repo.get_profile()
        current = stored[0].model_dump(mode="json") if stored else None
        if change.kind == "new_profile":
            return _same(current, state)
        return current is not None and _same(_get(current, change.target), state)

    def _reminder(self, target: str) -> dict | None:
        return next((r for r in self._repo.list_reminders() if str(r["reminder_id"]) == target), None)

    def _write(self, found: ChangeSet, status: Literal["applied", "undone"]) -> None:
        """Move every change to its other side and set the status. Caps have their own append-only log
        and go first; they are never mixed with other kinds. Buys and sells go through the record,
        which works out the holdings; if the rest then fails, they are taken back."""
        undoing = status == "undone"
        rows: dict[str, dict | None] = {}
        reminders: dict[int, dict | None] = {}
        fields: dict[str, Any] = {}
        profile: dict | None = None
        touches_profile = False
        for change in found.changes:
            state = change.before if undoing else change.after
            if change.kind == "asset":
                if change.trade is None:
                    now = self._repo.get_asset_row(change.target)
                    if now and now["holding"] and not (state and state["holding"]):
                        raise ChangeConflict(f"{change.target} is in your portfolio now, so it has to stay.")
                    rows[change.target] = state
            elif change.kind == "cap":
                caps.set_by_user(self._repo, self._settings, change.target, state, found.title)
            elif change.kind == "reminder":
                if not change.target:
                    change.target = str(self._repo.next_reminder_id())
                elif not undoing:
                    change.before = self._reminder(change.target)  # with the date it has now, for Undo
                reminders[int(change.target)] = state
            elif change.kind == "new_profile":
                profile, touches_profile = state, True
            else:
                fields[change.target] = state
        if fields:
            stored = self._repo.get_profile()
            if stored is None:
                raise ChangeConflict("There is no saved profile any more.")
            profile, touches_profile = _with(stored[0].model_dump(mode="json"), fields), True

        service = TransactionService()
        try:
            record = self._undo_trades(service, found) if undoing else self._apply_trades(service, found)
        except TransactionError as exc:
            raise ChangeConflict(str(exc)) from exc
        try:
            if undoing and record:
                rows |= self._rows_after_undo(found, record)
            if not undoing:  # what the record made of it, which is what Undo compares with
                for change in found.changes:
                    if change.trade:
                        change.after = self._repo.get_asset_row(change.target)
            self._repo.write_assistant_state(
                DEFAULT_PROFILE_ID, found.set_id, status, rows,
                {"profile": profile} if touches_profile else {},
                changes=[c.model_dump(mode="json") for c in found.changes],
                record=record.model_dump(mode="json") if record else None, reminders=reminders)
        except Exception:
            if record:
                service.undo(record)
            raise
        if touches_profile:
            exclusions.refresh_soon(self._repo)
        traded = [c.target for c in found.changes if c.trade]
        self._add_entry_rates(traded)
        share_splits.check_soon(self._repo, traded)

    @staticmethod
    def _apply_trades(service: TransactionService, found: ChangeSet) -> TransactionChange | None:
        trades = {c.target: c.trade for c in found.changes if c.trade}
        if not trades:
            return None
        forget = [symbol for symbol, t in trades.items() if t.forget]
        return service.apply(
            add=[entry for t in trades.values() for entry in t.add],
            correct={tx_id: entry for t in trades.values() for tx_id, entry in t.correct.items()},
            delete=[*(tx_id for t in trades.values() for tx_id in t.delete),
                    *(entry.tx_id for symbol in forget for entry in service.list(symbol=symbol))],
            unlist=forget)

    def _undo_trades(self, service: TransactionService, found: ChangeSet) -> TransactionChange | None:
        saved = self._repo.get_assistant_record(found.set_id)
        if saved is None:
            return None
        # Not validated again: an old entry may hold what is refused today.
        for side in ("before", "after"):
            saved[side] = [Transaction.model_construct(**t) for t in saved[side]]
        return service.undo(TransactionChange.model_construct(**saved))

    def _rows_after_undo(self, found: ChangeSet, record: TransactionChange) -> dict[str, dict | None]:
        """What the record of buys and sells does not hold: the reference price of an asset that was
        only watched, and the notes of one that had been removed."""
        rows = {}
        for change in found.changes:
            if change.trade and change.before:
                now = self._repo.get_asset_row(change.target)
                watched = now and now["holding"] is None and change.before["holding"] is None
                if watched or change.target in record.new_entries:
                    rows[change.target] = change.before
        return rows

    def _add_entry_rates(self, symbols: list[str]) -> None:
        if len(symbols) > FX_AT_ONCE:
            return  # one download per purchase date: too long to wait for, the backfill does it
        for symbol in symbols:
            row = self._repo.get_asset_row(symbol)
            if row and row["holding"] and row["holding"]["entry_fx_rate"] is None:
                record_entry_fx(self._repo, self._repo.get_asset_entry_id(symbol))
