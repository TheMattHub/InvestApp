"""The trading log: append-only and chained by hashes.

Limits, locks and fills are read back from this log, so an edit made outside the app breaks the
chain, and a broken chain stops trading. Database triggers (storage.py) refuse edits and deletions.
"""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from investapp.storage import get_connection

_START = "0" * 64


class LedgerBroken(RuntimeError):
    """The log was changed outside the app, or cannot be read."""


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


@contextmanager
def exclusive() -> Iterator[sqlite3.Connection]:
    """One writer at a time, across threads and processes; rolls back on any error."""
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _digest(prev: str, created_at: str, kind: str, actor: str, payload: str) -> str:
    # As JSON, so that moving text from one field to the next changes the hash.
    return hashlib.sha256(json.dumps([prev, created_at, kind, actor, payload]).encode()).hexdigest()


def read(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every entry, oldest first, after checking the whole chain."""
    # The chain alone cannot show that the newest entries were cut off; SQLite's own counter can.
    # One statement for both, so that an entry written meanwhile cannot look like a missing one.
    rows = conn.execute(
        "SELECT c.written, log.* FROM (SELECT (SELECT seq FROM sqlite_sequence WHERE name = 'trading_log') AS written) c "
        "LEFT JOIN trading_log log ORDER BY log.seq ASC"
    ).fetchall()
    written = rows[0]["written"] or 0
    rows = [row for row in rows if row["seq"] is not None]  # an empty log is one row without an entry
    prev = _START
    events = []
    for number, row in enumerate(rows, start=1):
        expected = _digest(prev, row["created_at"], row["kind"], row["actor"], row["payload_json"])
        if row["seq"] != number or row["prev_hash"] != prev or row["hash"] != expected:
            raise LedgerBroken(f"entry {number} of the trading log was changed")
        prev = row["hash"]
        events.append({"seq": number, "created_at": row["created_at"], "kind": row["kind"],
                       "actor": row["actor"], "data": json.loads(row["payload_json"])})
    if written != len(rows):
        raise LedgerBroken("entries are missing from the trading log")
    return events


def append(conn: sqlite3.Connection, kind: str, actor: str, data: dict[str, Any]) -> None:
    """Add an entry. Call inside `exclusive()`, so that two writers cannot share a predecessor."""
    last = conn.execute("SELECT hash FROM trading_log ORDER BY seq DESC LIMIT 1").fetchone()
    prev = last["hash"] if last else _START
    created_at, payload = now_iso(), json.dumps(data, sort_keys=True, allow_nan=False)
    conn.execute(
        "INSERT INTO trading_log (created_at, kind, actor, payload_json, prev_hash, hash) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (created_at, kind, actor, payload, prev, _digest(prev, created_at, kind, actor, payload)),
    )
