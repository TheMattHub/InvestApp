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
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from investapp.config import get_settings, resolve_path
from investapp.services.app_settings import SECRET_KEYS, AppSettingsService

logger = logging.getLogger(__name__)

_PREFIX = "investapp-"
_SUFFIX = ".db.gz"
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


def create_backup(keep: int) -> Path:
    """Write one compressed copy next to the database and delete all but the newest `keep`."""
    target_dir = backup_dir()
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A killed run can leave an unfinished copy, secrets included.
    for leftover in target_dir.glob(".tmp-*"):
        shutil.rmtree(leftover, ignore_errors=True)
    settings = AppSettingsService()
    secret_values = [value for key in SECRET_KEYS if (value := settings.get(key))]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = target_dir / f"{_PREFIX}{stamp}{_SUFFIX}"

    # The unfinished copy still holds the secrets: it stays in a private directory, which is
    # removed on any error. It is on the same disk so the final rename is atomic.
    with tempfile.TemporaryDirectory(prefix=".tmp-", dir=target_dir) as work:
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
        os.replace(packed, target)

    for old in sorted(target_dir.glob(f"{_PREFIX}*{_SUFFIX}"), reverse=True)[max(keep, 1):]:
        old.unlink()
    logger.info("Database backup written: %s", target.name)
    return target
