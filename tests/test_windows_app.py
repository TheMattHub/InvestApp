"""The installed Windows app: where it keeps the records, and what its Start menu entries do."""
import re

import pytest
from investapp import config, manage, windows_app
from investapp.config import PROJECT_ROOT


def test_an_installed_app_keeps_the_records_apart_from_the_program(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    assert config._data_root() == tmp_path  # a copy from Git stays as it was
    (tmp_path / config.INSTALLED_MARKER).write_text("")
    assert config._data_root() == tmp_path / "Local" / "InvestApp"


@pytest.fixture
def app(monkeypatch):
    """The launcher with a pretend server; `events` lists what happened."""
    events: list[str] = []
    monkeypatch.setattr(windows_app, "_own_server", lambda: 0)
    monkeypatch.setattr(windows_app, "_show_until", lambda done, text: done.wait())
    monkeypatch.setattr(windows_app.webbrowser, "open", lambda url: events.append("browser"))
    monkeypatch.setattr(windows_app, "_message", lambda text, kind: events.append(text) or 0)
    monkeypatch.setattr(manage, "_answers", lambda settings: False)
    monkeypatch.setattr(manage, "cmd_start", lambda: events.append("start") or 0)
    monkeypatch.setattr(manage, "cmd_stop", lambda: events.append("stop") or 0)
    return events


def test_open_starts_and_shows_the_page(app) -> None:
    assert windows_app.main([]) == 0
    assert app == ["start", "browser"]


def test_starting_at_sign_in_opens_no_browser(app) -> None:
    assert windows_app.main(["start"]) == 0
    assert app == ["start"]


def test_a_failed_start_is_shown_in_a_window(app, monkeypatch) -> None:
    monkeypatch.setattr(manage, "cmd_start", lambda: print("Port 8765 is used by another program.") or 1)
    assert windows_app.main(["open"]) == 1
    assert len(app) == 1 and "Port 8765 is used" in app[0]


def test_a_crash_while_starting_is_shown_too(app, monkeypatch) -> None:
    def crash() -> int:
        raise OSError("disk full")
    monkeypatch.setattr(manage, "cmd_start", crash)
    assert windows_app.main(["open"]) == 1
    assert "disk full" in app[0]


@pytest.mark.parametrize("answer, after", [(windows_app._YES, ["stop", "start", "browser"]), (7, [])])
def test_another_copy_is_stopped_only_after_a_yes(app, monkeypatch, answer, after) -> None:
    monkeypatch.setattr(manage, "_answers", lambda settings: True)
    monkeypatch.setattr(windows_app, "_message", lambda text, kind: answer)
    windows_app.main(["open"])
    assert app == after


def test_an_update_stops_only_its_own_server(app, monkeypatch) -> None:
    monkeypatch.setattr(manage, "_answers", lambda settings: True)
    assert windows_app.main(["release"]) == 0
    assert app == []
    monkeypatch.setattr(windows_app, "_own_server", lambda: 42)
    assert windows_app.main(["release"]) == 0
    assert app == ["stop"]


def test_the_installer_and_the_launcher_agree() -> None:
    script = (PROJECT_ROOT / "installer/windows/investapp.iss").read_text(encoding="utf-8")
    used = set(re.findall(r"investapp\.windows_app (\w+)\"", script)) | set(re.findall(r"RunApp\('(\w+)'\)", script))
    assert used == set(windows_app._COMMANDS)
