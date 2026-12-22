"""Full database copies without secrets.

The JSON export on the Data page carries the user's records only. This copy holds everything
(AI decisions, caps, price history) and is what a host needs to recover from a broken disk or a
bad upgrade. API keys, tokens and passwords saved on the Config page are removed from the copy.
"""

import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from investapp.config import get_settings, resolve_path
from investapp.services.app_settings import SECRET_KEYS, AppSettingsService

logger = logging.getLogger(__name__)

_PREFIX = "investapp-"
_SUFFIX = ".db.gz"
_LEFTOVER_SECONDS = 3600
# Free-text columns where an error message could quote a key (e.g. inside a request URL).
_TEXT_COLUMNS = (
    ("notification_deliveries", "error_message"),
    ("job_runs", "error_message"),
    ("job_runs", "result_json"),
)


def backup_dir() -> Path:
    return resolve_path(get_settings().database_path).parent / "backups"


def _strip_secrets(connection: sqlite3.Connection, secret_values: list[str]) -> None:
    marks = ",".join("?" * len(SECRET_KEYS))
    connection.execute(f"DELETE FROM app_settings WHERE key IN ({marks})", sorted(SECRET_KEYS))
    connection.execute("DELETE FROM trading_secret")
    for table, column in _TEXT_COLUMNS:
        for value in secret_values:
            connection.execute(
                f"UPDATE {table} SET {column} = replace({column}, ?, '[removed]') "
                f"WHERE instr({column}, ?) > 0",
                (value, value),
            )
    connection.commit()
    # Deleted values stay readable in free pages until the file is rebuilt.
    connection.execute("VACUUM")
    connection.execute("PRAGMA journal_mode = DELETE")


def _remove_leftovers(target_dir: Path) -> None:
    """A killed run can leave an unfinished copy, secrets included. The age check spares a copy
    that another request is writing right now."""
    for leftover in target_dir.glob(".tmp-*"):
        if time.time() - leftover.stat().st_mtime > _LEFTOVER_SECONDS:
            shutil.rmtree(leftover, ignore_errors=True)


def write_copy(target: Path) -> None:
    """Write a compressed copy of the database, without secrets, to `target`."""
    work_root = backup_dir()
    work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _remove_leftovers(work_root)
    settings = AppSettingsService()
    secret_values = [value for key in SECRET_KEYS if (value := settings.get(key))]

    # The unfinished copy still holds the secrets: it stays in a private directory next to the
    # database, which is removed on any error.
    with tempfile.TemporaryDirectory(prefix=".tmp-", dir=work_root) as work:
        plain, packed = Path(work) / "copy.db", Path(work) / "copy.db.gz"
        source_path = resolve_path(get_settings().database_path)
        with (
            closing(sqlite3.connect(source_path, timeout=30)) as source,
            closing(sqlite3.connect(plain)) as copy,
        ):
            source.backup(copy)
            _strip_secrets(copy, secret_values)
        with plain.open("rb") as raw, gzip.open(packed, "wb", compresslevel=6) as out:
            shutil.copyfileobj(raw, out)
        os.chmod(packed, 0o600)
        shutil.move(packed, target)


def copy_name() -> str:
    return f"{_PREFIX}{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}{_SUFFIX}"


def create_backup(keep: int) -> Path:
    """Write one copy to the backups folder and delete all but the newest `keep`."""
    target = backup_dir() / copy_name()
    write_copy(target)
    for old in sorted(target.parent.glob(f"{_PREFIX}*{_SUFFIX}"), reverse=True)[max(keep, 1):]:
        old.unlink()
    logger.info("Database backup written: %s", target.name)
    return target
