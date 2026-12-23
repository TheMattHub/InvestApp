"""Starting, stopping and updating from the command line, mostly on Windows' account."""
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from investapp import manage
from investapp.app import create_app
from investapp.config import get_settings


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "STATE_FILE", tmp_path / "services.json")
    monkeypatch.setattr(manage, "LOG_FILE", tmp_path / "web.log")
    monkeypatch.setattr(manage, "init_db", lambda: None)


@pytest.fixture
def other_program():
    """A running program that is not InvestApp, as after a restart of the computer."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait()


def test_a_reused_process_number_is_neither_trusted_nor_stopped(state, other_program, monkeypatch, capsys) -> None:
    monkeypatch.setattr(manage, "_answers", lambda settings: False)
    manage._save_state({"pid": other_program.pid, "port": 1})
    assert manage.cmd_status() == 1
    assert manage.cmd_stop() == 0
    assert other_program.poll() is None
    assert "not running" in capsys.readouterr().out


def test_another_program_on_the_port_is_not_stopped(state, monkeypatch, capsys) -> None:
    monkeypatch.setattr(manage, "_answers", lambda settings: False)
    monkeypatch.setattr(manage, "_wait_port_available", lambda host, port: False)
    monkeypatch.setattr(manage, "_get_pid_on_port", lambda port: os.getpid())
    monkeypatch.setattr(manage, "_terminate", lambda pid: pytest.fail("stopped a stranger"))
    assert manage.cmd_start() == 1
    assert "another program" in capsys.readouterr().out
    assert manage.cmd_stop() == 0


@pytest.mark.parametrize("stamp, restarted", [("current", False), ("older", True), (None, True)])
def test_an_updated_app_is_restarted(state, monkeypatch, stamp, restarted) -> None:
    calls = []
    monkeypatch.setattr(manage, "_server_pid", lambda state, port: 4242)
    monkeypatch.setattr(manage, "_code_stamp", lambda: "current")
    monkeypatch.setattr(manage, "cmd_stop", lambda: calls.append("stop") or 0)
    monkeypatch.setattr(manage, "_wait_port_available", lambda host, port: False)
    monkeypatch.setattr(manage, "_answers", lambda settings: False)
    manage._save_state({"pid": 4242} | ({"code": stamp} if stamp else {}))
    assert manage.cmd_start() == (1 if restarted else 0)
    assert calls == (["stop"] if restarted else [])


def test_the_listener_is_found_in_any_windows_language() -> None:
    netstat = """
Aktive Verbindungen

  Proto  Lokale Adresse         Remoteadresse          Status           PID
  TCP    127.0.0.1:8765         127.0.0.1:50111        HERGESTELLT      77
  TCP    127.0.0.1:18765        0.0.0.0:0              ABHÖREN          88
  TCP    127.0.0.1:8765         0.0.0.0:0              ABHÖREN          4242
"""
    assert manage._listener_in(netstat, 8765) == 4242
    assert manage._listener_in(netstat, 9000) is None


def test_every_address_is_opened_as_this_computer(monkeypatch) -> None:
    monkeypatch.setenv("INVESTAPP_WEB_HOST", "0.0.0.0")
    monkeypatch.setenv("INVESTAPP_WEB_PORT", "8765")
    get_settings.cache_clear()
    assert manage._local_url(get_settings()) == "http://127.0.0.1:8765"


def test_scripts_have_their_type_whatever_the_computer_says(monkeypatch, tmp_path) -> None:
    import mimetypes
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "x.db"))
    get_settings.cache_clear()
    mimetypes.add_type("text/plain", ".js")  # as some programs leave it in the Windows registry
    client = TestClient(create_app())
    assert "javascript" in client.get("/static/chart-4.4.0.umd.js").headers["content-type"]
