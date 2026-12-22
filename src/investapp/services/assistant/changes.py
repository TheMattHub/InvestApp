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

from investapp.models import AssetCandidate, UserProfile
from investapp.services import caps
from investapp.services.app_settings import AppSettingsService
from investapp.services.portfolio import record_entry_fx
from investapp.services.profile import ProfileService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

MODE_ASK, MODE_FULL = "ask", "full"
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


class Change(BaseModel):
    kind: Literal["new_profile", "profile", "asset", "cap"]
    target: str  # profile field, symbol or cap key
    before: Any = None
    after: Any = None
    needs_ok: bool = False  # asks even in Full mode
    lines: list[Line] = Field(default_factory=list)


class ChangeSet(BaseModel):
    set_id: int
    created_at: str
    source: str
    title: str
    status: Literal["proposed", "applied", "dismissed", "undone"]
    changes: list[Change]


# --- Text for the list -----------------------------------------------------------------------

def _number(value: float) -> str:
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
        return f"{_number(value)} {currency}"
    if field.endswith("max_drawdown_comfort") or field == "max_ter_pct":
        return f"{_number(value)}%"
    if field.endswith("emergency_fund_months"):
        return f"{value} months"
    text = str(value)
    return text if field in ("display_name", "country", "base_currency") \
        else text.replace("_", " ").capitalize()


def _asset_line(row: dict | None) -> str:
    if row is None:
        return "Not followed"
    holding = row["holding"]
    if holding is None:
        return "Watching"
    text = f"{_number(holding['quantity'])} shares"
    if row["entry_price"] is not None:
        text += f" at {_number(row['entry_price'])} {row['price_currency'] or ''}".rstrip()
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


def asset_change(symbol: str, name: str, before: dict | None, after: dict | None) -> Change:
    loses_holding = bool(before and before["holding"]) and not (after and after["holding"])
    return Change(
        kind="asset", target=symbol, before=before, after=after, needs_ok=loses_holding,
        lines=[Line(label=f"{symbol}, {name}", before=_asset_line(before), after=_asset_line(after))])


def new_row(asset: AssetCandidate, holding: dict | None = None, price: float | None = None,
            currency: str | None = None) -> dict:
    return {
        "asset_id": asset.asset_id, "name": asset.name, "entry_price": price,
        "price_currency": currency or asset.price_currency, "notes": "", "added_at": None,
        "holding": holding,
    }


def new_holding(asset: AssetCandidate, quantity: float, purchase_date: str | None) -> dict:
    return {
        "quantity": quantity, "purchase_date": purchase_date, "is_external": False,
        "asset_type": asset.asset_type, "regions": asset.regions, "sectors": asset.sectors,
        "themes": asset.themes, "entry_fx_rate": None, "entry_fx_date": None, "entry_fx_pair": None,
    }


def cap_change(repo: AppRepository, settings: AppSettingsService, key: str, value: float) -> list[Change]:
    """Set a generic cap (a fraction). Refuses values the caps would not keep."""
    current = caps.current_caps(repo, settings)[key]
    kept = caps.clamp_cap(key, value, caps.outer_bounds(settings))
    if abs(kept - value) > 1e-9:
        low = caps.clamp_cap(key, 0.0, caps.outer_bounds(settings))
        high = caps.clamp_cap(key, 1.0, caps.outer_bounds(settings))
        raise InvalidChange(
            f"{_CAP_LABELS[key]} can be set between {_number(low * 100)}% and {_number(high * 100)}%. "
            "The upper limit is yours to move, on the Portfolio page.")
    if abs(value - current) < 1e-9:
        return []
    return [Change(kind="cap", target=key, before=current, after=value, needs_ok=value > current,
                   lines=[Line(label=_CAP_LABELS[key], before=f"{_number(current * 100)}%",
                               after=f"{_number(value * 100)}%")])]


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
        return MODE_FULL if self._settings.get("assistant_mode") == MODE_FULL else MODE_ASK

    def propose(self, title: str, changes: list[Change], source: str,
                always_ask: bool = False) -> ChangeSet | None:
        """Log the list as proposed; in Full mode also apply it, unless a change always asks.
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
            self._write(found, "applied", {i: c.after for i, c in enumerate(found.changes)})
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
                                     "Undoing it now also overwrites the later change.")
            self._write(found, "undone", {i: c.before for i, c in enumerate(found.changes)})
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
        stored = self._repo.get_profile()
        current = stored[0].model_dump(mode="json") if stored else None
        if change.kind == "new_profile":
            return _same(current, state)
        return current is not None and _same(_get(current, change.target), state)

    def _write(self, found: ChangeSet, status: str, states: dict[int, Any]) -> None:
        """Move every change to its state and set the status, in one transaction. Caps have their
        own append-only log and go first; they are never mixed with other kinds."""
        rows: dict[str, dict | None] = {}
        fields: dict[str, Any] = {}
        profile: dict | None = None
        touches_profile = False
        for i, change in enumerate(found.changes):
            if change.kind == "asset":
                rows[change.target] = states[i]
            elif change.kind == "cap":
                caps.set_by_user(self._repo, self._settings, change.target, states[i], found.title)
            elif change.kind == "new_profile":
                profile, touches_profile = states[i], True
            else:
                fields[change.target] = states[i]
        if fields:
            stored = self._repo.get_profile()
            if stored is None:
                raise ChangeConflict("There is no saved profile any more.")
            profile, touches_profile = _with(stored[0].model_dump(mode="json"), fields), True
        self._repo.write_assistant_state(
            DEFAULT_PROFILE_ID, found.set_id, status, rows,
            {"profile": profile} if touches_profile else {})
        if len(rows) > FX_AT_ONCE:
            return  # one download per purchase date: too long to wait for, the backfill does it
        for symbol, row in rows.items():
            if row and row["holding"] and row["holding"]["entry_fx_rate"] is None:
                entry_id = self._repo.get_asset_entry_id(symbol)
                if entry_id is not None:
                    record_entry_fx(self._repo, entry_id)
