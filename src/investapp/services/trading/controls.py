"""Level, limits, locks and the pause. Only the signed-in user may change them.

Imported by the Trading page's router, the command line and the engine, never by AI code. Making
anything stricter needs no password; making anything looser does.
"""

import hashlib
import hmac
import math
import secrets
import sqlite3
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from investapp.auth import _FailureLimiter
from investapp.services.trading import ledger
from investapp.services.trading.checkpoint import LOCKABLE_TYPES, Controls
from investapp.storage import get_connection

MIN_PASSWORD = 8
# A higher number allows more.
_LIMITS = ("budget", "small_trade", "max_trade", "max_asset", "max_day_value", "max_day_trades",
           "max_day_loss", "max_total_loss")
_LOSS_CAPS = ("max_day_loss", "max_total_loss")
_EDITABLE = {"level", "paused", "locked_cash", "locks", *_LIMITS}
_attempts = _FailureLimiter()  # 10 wrong passwords in 5 minutes, for everyone together


class ControlError(ValueError):
    """The change is not possible; the text is for the user."""


class PasswordNeeded(PermissionError):
    """The change makes something looser and no correct trading password came with it."""


def current(events: list[dict[str, Any]]) -> Controls:
    """The newest settings in a checked log."""
    for event in reversed(events):
        if event["kind"] == "controls":
            return Controls(**event["data"])
    return Controls()


def store(conn: sqlite3.Connection, controls: Controls, actor: str) -> None:
    ledger.append(conn, "controls", actor, controls.model_dump())
    if controls.paused or controls.level < 2:
        cancel_waiting(conn, "Cancelled because trading was stopped.")


def cancel_waiting(conn: sqlite3.Connection, why: str, account_id: str | None = None) -> None:
    conn.execute(
        "UPDATE trading_orders SET status = 'cancelled', updated_at = ?, message = ? "
        "WHERE status = 'waiting' AND account_id = COALESCE(?, account_id)",
        (ledger.now_iso(), why, account_id),
    )


# ── Password ──────────────────────────────────────────────────────────

def _hash(password: str, salt: bytes) -> str:
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def _stored_hash() -> str | None:
    with get_connection() as conn:
        row = conn.execute("SELECT hash FROM trading_secret WHERE id = 1").fetchone()
    return row["hash"] if row else None


def has_password() -> bool:
    return _stored_hash() is not None


def verify(password: str | None) -> None:
    stored = _stored_hash()
    if stored is None:
        raise PasswordNeeded("Set a trading password first.")
    if not password:
        raise PasswordNeeded("Enter your trading password.")
    if _attempts.blocked("trading"):
        raise PasswordNeeded("Too many wrong passwords. Wait five minutes.")
    if not hmac.compare_digest(_hash(password, bytes.fromhex(stored.split("$")[0])), stored):
        _attempts.record("trading")
        raise PasswordNeeded("Wrong trading password.")
    _attempts.clear("trading")


def set_password(new: str, old: str | None) -> None:
    if len(new) < MIN_PASSWORD:
        raise ControlError(f"Use at least {MIN_PASSWORD} characters.")
    first = not has_password()
    if not first:
        verify(old)
    hashed = _hash(new, secrets.token_bytes(16))
    with ledger.exclusive() as conn:
        if first:
            if conn.execute("SELECT 1 FROM trading_secret").fetchone():
                raise ControlError("A password was set just now. Reload the page.")
            # Whoever sets the first password gets no automatic trading that was allowed before,
            # for example by an older database restored from a backup, which holds no password.
            controls = current(ledger.read(conn))
            if controls.level > 3:
                store(conn, controls.model_copy(update={"level": 3}), "user")
        conn.execute("INSERT OR REPLACE INTO trading_secret (id, hash) VALUES (1, ?)", (hashed,))
        ledger.append(conn, "password", "user", {"first": first})


# ── Changes ───────────────────────────────────────────────────────────

def loosened(old: Controls, new: Controls) -> list[str]:
    """The fields that allow more than before."""
    def allowed(c: Controls, key: str) -> float:
        value = getattr(c, key)
        return math.inf if key in _LOSS_CAPS and value == 0 else value  # 0 = no loss cap

    fields = [k for k in _LIMITS if allowed(new, k) > allowed(old, k)]
    if new.level > old.level and new.level >= 4:
        fields.append("level")
    if new.level >= 4 and set(new.accounts) - set(old.accounts):
        fields.append("accounts")
    if old.paused and not new.paused:
        fields.append("paused")
    if new.locked_cash < old.locked_cash:
        fields.append("locked_cash")
    if any(lock not in new.locks for lock in old.locks):
        fields.append("locks")
    return fields


def _validate(c: Controls) -> None:
    for lock in c.locks:
        if lock.kind == "type" and lock.key not in LOCKABLE_TYPES:
            raise ControlError("That kind of asset cannot be locked.")
    if c.level < 4:
        return
    size = "small_trade" if c.level == 4 else "max_trade"
    needed = {
        "budget": "a trading budget", size: "the largest single trade",
        "max_asset": "the most in one asset", "max_day_value": "the most traded per day",
        "max_day_trades": "the number of trades per day", "max_day_loss": "a loss cap per day",
        "max_total_loss": "a total loss cap",
    }
    missing = [text for key, text in needed.items() if getattr(c, key) <= 0]
    if not c.currency:
        raise ControlError("Give the assistant a practice portfolio before choosing an automatic level.")
    if missing:
        raise ControlError("An automatic level needs " + ", ".join(missing) + ".")
    if c.max_total_loss > c.budget:
        raise ControlError("The total loss cap cannot be larger than the budget.")


def change(changes: dict[str, Any], password: str | None,
           results: dict[str, float | None] | None = None) -> Controls:
    """Apply the user's changes. `results` holds the automation's result now in each account: ending
    a pause restarts both loss counts from it, or the same loss would pause trading again at once."""
    if unknown := set(changes) - _EDITABLE:
        raise ControlError(f"Unknown setting: {', '.join(sorted(unknown))}")

    def build(old: Controls) -> Controls:
        try:
            new = Controls(**{**old.model_dump(), **changes})
        except ValidationError as exc:
            raise ControlError("One of the values is not valid.") from exc
        if old.paused and not new.paused:
            if any((results or {}).get(a) is None for a in new.accounts):
                raise ControlError("The current result is unknown because a price is missing. Try again later.")
            new.pause_reason = ""
        elif new.paused and not old.paused:
            new.pause_reason = "Paused by you."
        _validate(new)
        return new

    return _apply(build, password, results or {})


def set_access(account_id: str, currency: str, allowed: bool, password: str | None, actor: str = "user") -> Controls:
    """Let the AI trade in an account, or stop it there."""
    def build(old: Controls) -> Controls:
        accounts = [a for a in old.accounts if a != account_id]
        if not allowed:
            return old.model_copy(update={"accounts": accounts})
        if accounts and old.currency != currency:
            raise ControlError(f"The assistant's portfolios must all be in {old.currency}.")
        update: dict[str, Any] = {"accounts": [*accounts, account_id], "currency": currency}
        if old.currency and old.currency != currency:
            # Limits typed in another currency would mean something else now.
            update |= {k: 0 for k in _LIMITS} | {"level": min(old.level, 3), "locked_cash": 0}
        return old.model_copy(update=update)

    return _apply(build, password, {}, actor)


def _apply(build: Callable[[Controls], Controls], password: str | None,
           results: dict[str, float | None], actor: str = "user") -> Controls:
    with get_connection() as conn:
        old = current(ledger.read(conn))
    verified = bool(loosened(old, build(old)))
    if verified:
        verify(password)  # outside the exclusive part: the hash is slow on purpose
    with ledger.exclusive() as conn:
        old = current(ledger.read(conn))
        new = build(old)
        if loosened(old, new) and not verified:
            raise PasswordNeeded("The settings changed meanwhile. Reload the page.")
        if new != old:
            store(conn, new, actor)
            for account_id in set(old.accounts) - set(new.accounts):
                cancel_waiting(conn, "The assistant may no longer trade in this portfolio.", account_id)
            if old.paused and not new.paused:
                for account_id in new.accounts:
                    ledger.append(conn, "day", "user", {
                        "account_id": account_id, "result": results[account_id], "restart": True})
    return new


def pause(conn: sqlite3.Connection, controls: Controls, actor: str, reason: str) -> None:
    if not controls.paused:
        store(conn, controls.model_copy(update={"paused": True, "pause_reason": reason}), actor)


def reset() -> str:
    """For the command line on the machine itself: forgotten password or a damaged log."""
    with ledger.exclusive() as conn:
        conn.execute("DELETE FROM trading_secret")
        try:
            controls = current(ledger.read(conn))
            note = "Trading password removed. Limits and locks are unchanged."
        except (ledger.LedgerBroken, ValueError):
            name = "trading_log_damaged_" + ledger.now_iso()[:19].translate(str.maketrans("", "", "-:T"))
            conn.execute(f"ALTER TABLE trading_log RENAME TO {name}")
            conn.execute("DROP TRIGGER IF EXISTS trading_log_no_update")
            conn.execute("DROP TRIGGER IF EXISTS trading_log_no_delete")
            controls = None
            note = f"The damaged log was kept as {name}. Set up trading, limits and locks again."
        if controls:
            store(conn, controls.model_copy(update={
                "level": min(controls.level, 2), "paused": True, "pause_reason": "Reset on the command line."}),
                "command line")
    if controls is None:
        from investapp.storage import init_db

        init_db()  # creates the new, empty log
        with ledger.exclusive() as conn:
            store(conn, Controls(paused=True, pause_reason="Reset after a damaged log."), "command line")
    return note
