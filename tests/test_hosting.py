"""What an always-on host relies on: install files, image contents, backups, missed jobs."""

import gzip
import json
import os
import re
import sqlite3
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from investapp import app as app_module
from investapp.app import create_app, schedule_missed_jobs
from investapp.config import PROJECT_ROOT, get_settings
from investapp.models import UserProfile
from investapp.services import db_backup
from investapp.services.app_settings import SECRET_KEYS
from investapp.storage import AppRepository, get_connection, init_db

STATIC = PROJECT_ROOT / "src" / "investapp" / "static"


@pytest.fixture()
def repo(monkeypatch, tmp_path) -> AppRepository:
    _use_db(monkeypatch, tmp_path / "host.db")
    return AppRepository()


def _use_db(monkeypatch, path: Path) -> None:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(path))
    get_settings.cache_clear()
    init_db()


# ---- home-screen install ---------------------------------------------------------------

def test_manifest_and_icons(repo):
    client = TestClient(create_app())
    response = client.get("/static/manifest.webmanifest")
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = response.json()
    assert (manifest["display"], manifest["start_url"], manifest["scope"]) == ("standalone", "/", "/")
    assert {"192x192", "512x512"} <= {i["sizes"] for i in manifest["icons"]}
    assert "maskable" in {i["purpose"] for i in manifest["icons"]}
    for icon in manifest["icons"]:
        png = client.get(icon["src"]).content
        width, height = struct.unpack(">II", png[16:24])
        assert f"{width}x{height}" == icon["sizes"]


@pytest.mark.parametrize("path", ["/", "/login"])
def test_pages_link_the_install_files_and_load_nothing_external(repo, monkeypatch, path):
    if path == "/login":
        monkeypatch.setenv("INVESTAPP_AUTH_USERNAME", "u")
        monkeypatch.setenv("INVESTAPP_AUTH_PASSWORD", "p")
        get_settings.cache_clear()
    client = TestClient(create_app())
    html = client.get(path).text
    head = html[: html.index("</head>")]
    assert 'rel="manifest"' in head and 'rel="apple-touch-icon"' in head
    assert "viewport-fit=cover" in head
    # Without the cookie a login proxy in front of the app would block the manifest.
    assert re.search(r'<link rel="manifest"[^>]+crossorigin="use-credentials"', head)
    for url in re.findall(r'<(?:script|link)[^>]+(?:src|href)="([^"]+)"', head):
        assert url.startswith("/static/"), url
        assert client.get(url).status_code == 200, url


# ---- Docker image ----------------------------------------------------------------------

def test_image_contains_what_the_app_reads_at_run_time():
    dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    for folder in ("src/", "scripts/", "data/universes/"):
        assert re.search(rf"^COPY {folder} ", dockerfile, re.M), folder
    ignored = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "*" in ignored and "!.env" not in ignored


def test_compose_pins_the_database_to_the_volume():
    compose = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "INVESTAPP_DATABASE_PATH: /data/investapp.db" in compose
    assert "investapp-data:/data" in compose
    assert '"127.0.0.1:8080:8080"' in compose


# ---- backups ---------------------------------------------------------------------------

def _save_holding(repo, symbol="ACME", quantity=3.0):
    entry = repo.add_to_watchlist("default", symbol, symbol, "", 10.0, "EUR", "")
    repo.save_holding_metadata(
        entry_id=entry.entry_id, quantity=quantity, purchase_date="2026-01-05",
        is_external=False, asset_type="stock", regions=[], sectors=[], themes=[],
    )


def test_database_backup_is_complete_and_has_no_secrets(repo, monkeypatch, tmp_path):
    secrets = {key: f"secret-value-{key}" for key in SECRET_KEYS}
    repo.save_settings({**secrets, "ai_provider": "none"})
    monkeypatch.setenv("INVESTAPP_GITHUB_TOKEN", "unused")
    _save_holding(repo)
    run = repo.start_job_run("x")
    repo.finish_job_run(run, "failed", {}, "GET /bot" + secrets["telegram_bot_token"])

    leftover = db_backup.backup_dir() / ".tmp-killed"
    leftover.mkdir(parents=True)
    (db_backup.backup_dir() / ".tmp-in-use").mkdir()
    os.utime(leftover, (0, 0))
    path = db_backup.create_backup(keep=7)
    raw = gzip.decompress(path.read_bytes())
    assert b"secret-value" not in raw
    assert [p.name for p in db_backup.backup_dir().iterdir() if p.name != ".tmp-in-use"] == [path.name]
    assert (db_backup.backup_dir() / ".tmp-in-use").exists()

    restored = tmp_path / "restored.db"
    restored.write_bytes(raw)
    connection = sqlite3.connect(restored)
    assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert connection.execute("SELECT quantity FROM holding_metadata").fetchall() == [(3.0,)]
    assert connection.execute("SELECT key FROM app_settings").fetchall() == [("ai_provider",)]
    connection.close()
    assert repo.get_all_settings()["github_token"] == secrets["github_token"]  # original untouched


def test_full_copy_download(repo, monkeypatch, tmp_path):
    monkeypatch.setattr(db_backup.tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    repo.save_settings({"smtp_password": "secret-value"})
    _save_holding(repo)
    response = TestClient(create_app()).get("/api/data/full-copy")
    assert response.status_code == 200
    assert re.search(r'filename="investapp-\d{8}T\d{6}Z\.db\.gz"', response.headers["content-disposition"])
    raw = gzip.decompress(response.content)
    assert raw.startswith(b"SQLite format 3") and b"ACME" in raw and b"secret-value" not in raw
    # Nothing stays behind, and the nightly copies are not touched.
    assert list((tmp_path / "tmp").iterdir()) == []
    assert list(db_backup.backup_dir().iterdir()) == []


def test_old_database_backups_are_deleted(repo):
    folder = db_backup.backup_dir()
    folder.mkdir()
    for day in range(1, 5):
        (folder / f"investapp-2026010{day}T000000Z.db.gz").touch()
    (folder / "mine.txt").touch()
    newest = db_backup.create_backup(keep=2)
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        ["investapp-20260104T000000Z.db.gz", newest.name, "mine.txt"])


def test_json_export_has_no_secrets_and_restores_holdings(repo, monkeypatch, tmp_path):
    repo.save_settings({key: "secret-value" for key in SECRET_KEYS})
    _save_holding(repo, "ACME", 3.0)
    _save_holding(repo, "OTHER", 5.0)
    data = json.loads(json.dumps(repo.export_data()))
    assert "secret-value" not in json.dumps(data)

    _use_db(monkeypatch, tmp_path / "new-host.db")
    repo.add_to_watchlist("default", "OTHER", "OTHER", "", None, None, "")  # already watched there
    counts = repo.import_data(data)
    assert counts["holding_metadata"] == 2
    symbols = {e.entry_id: e.symbol for e in repo.get_watchlist()}
    held = repo.get_all_holding_metadata("default")
    assert {symbols[i]: m.quantity for i, m in held.items()} == {"ACME": 3.0, "OTHER": 5.0}


def test_import_keeps_virtual_holdings_in_their_own_portfolio(repo, monkeypatch, tmp_path):
    def add(name, symbol=None):
        with get_connection() as c:
            pid = c.execute(
                "INSERT INTO virtual_portfolios (profile_id, name, created_at) "
                "VALUES ('default', ?, '2026-01-01')", (name,)).lastrowid
            if symbol:
                c.execute(
                    "INSERT INTO virtual_holdings (portfolio_id, symbol, name, quantity, entry_price) "
                    "VALUES (?, ?, ?, 1, 1)", (pid, symbol, symbol))

    add("Growth", "ACME")
    data = repo.export_data()
    _use_db(monkeypatch, tmp_path / "other.db")
    add("Growth")
    add("Income")
    repo.import_data(data)
    with get_connection() as c:
        rows = c.execute(
            "SELECT p.name FROM virtual_holdings h JOIN virtual_portfolios p USING (portfolio_id)"
        ).fetchall()
    assert [r["name"] for r in rows] == ["Growth"]


def test_failed_telegram_delivery_does_not_store_the_token(repo, monkeypatch):
    from investapp.services.notifications import NotificationService
    from investapp.services.profile import ProfileService

    repo.save_settings({"telegram_bot_token": "123:token-value"})
    monkeypatch.setattr(
        httpx.Client, "post",
        lambda self, url, **k: httpx.Response(404, request=httpx.Request("POST", url)))
    profile: UserProfile = ProfileService().default_profile()
    profile.notification_preferences.telegram_enabled = True
    profile.notification_preferences.telegram_chat_id = "1"
    NotificationService(repo).send_test_notification(profile, "telegram", "default")
    error = repo.list_notification_deliveries(limit=1)[0].error_message
    assert "404" in error and "token-value" not in error


# ---- scheduled jobs across restarts ----------------------------------------------------

WEEKLY = "weekly_ai_analysis"


def _schedule(repo):
    from investapp.services.runtime import MonitoringWorkflow

    scheduler = app_module._build_scheduler(MonitoringWorkflow())
    return scheduler, schedule_missed_jobs(scheduler, repo)


def _record_run(started: datetime) -> None:
    with get_connection() as c:
        c.execute("DELETE FROM job_runs")
        c.execute("INSERT INTO job_runs (job_name, started_at, status) VALUES (?, ?, 'success')",
                  (WEEKLY, started.replace(microsecond=0).isoformat()))


def test_first_start_runs_no_weekly_job(repo):
    assert _schedule(repo)[1] == []


def test_missed_weekly_job_runs_once_after_a_restart(repo, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module.analysis_runner, "run_weekly_job", lambda: calls.append(1))
    _record_run(datetime.now(UTC) - timedelta(days=8))
    scheduler, missed = _schedule(repo)
    job = scheduler.get_job(WEEKLY)
    assert missed == [WEEKLY]
    assert job.next_run_time - datetime.now(UTC) < timedelta(minutes=6)
    job.func()
    assert calls == [1]
    assert repo.get_last_job_run(WEEKLY).status == "success"
    assert _schedule(repo)[1] == []  # recorded: the next restart leaves it alone


def test_job_that_ran_on_time_is_not_missed(repo):
    scheduler, _ = _schedule(repo)
    trigger = scheduler.get_job(WEEKLY).trigger
    last_slot = trigger.get_next_fire_time(None, datetime.now(UTC) - timedelta(days=7))
    _record_run(last_slot.astimezone(UTC))
    assert _schedule(repo)[1] == []


def test_failed_job_is_recorded(repo, monkeypatch):
    def fail():
        raise RuntimeError("boom")

    monkeypatch.setattr(app_module.analysis_runner, "run_weekly_job", fail)
    scheduler, _ = _schedule(repo)
    with pytest.raises(RuntimeError):
        scheduler.get_job(WEEKLY).func()
    last = repo.get_last_job_run(WEEKLY)
    assert (last.status, last.error_message) == ("failed", "boom")


def test_backup_job_follows_the_setting(repo, monkeypatch):
    assert _schedule(repo)[0].get_job("database_backup") is None
    monkeypatch.setenv("INVESTAPP_DB_BACKUP_KEEP", "7")
    get_settings.cache_clear()
    assert _schedule(repo)[0].get_job("database_backup") is not None
