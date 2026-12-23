"""
InvestApp process manager.

Commands
--------
  investapp start    — start the web server in the background
  investapp stop     — stop it
  investapp status   — show whether it is running
  investapp restart  — stop then start
  investapp logs     — print the last lines of the server log
  investapp open     — start (if needed) then open the dashboard in a browser
  investapp backup   — write a full database copy without keys or passwords
"""

import argparse
import ctypes
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from investapp.config import DATA_ROOT, PROJECT_ROOT, Settings, get_settings
from investapp.storage import init_db

STATE_FILE = DATA_ROOT / "data" / "runtime" / "services.json"
LOG_FILE   = DATA_ROOT / "data" / "logs" / "web.log"

if os.name == "nt":
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _PROCESS_QUERY = 0x1000
    _PROCESS_TERM  = 0x0001
    _STILL_ACTIVE  = 259

# Without it, a helper started from the windowless launcher flashes a black window.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _load_state() -> dict:
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def _save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=True), encoding="utf-8")


def _clear_state() -> None:
    if STATE_FILE.exists():
        STATE_FILE.unlink()


def _is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        h = _KERNEL32.OpenProcess(_PROCESS_QUERY, False, pid)
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(_KERNEL32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == _STILL_ACTIVE
        finally:
            _KERNEL32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate(pid: int) -> None:
    if os.name == "nt":
        h = _KERNEL32.OpenProcess(_PROCESS_TERM, False, pid)
        if h:
            try:
                _KERNEL32.TerminateProcess(h, 0)
            finally:
                _KERNEL32.CloseHandle(h)
    else:
        os.kill(pid, signal.SIGTERM)


def _force_kill(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=_NO_WINDOW)
    else:
        os.kill(pid, signal.SIGKILL)


def _wait_for_stop(pid: int, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _is_running(pid):
            return True
        time.sleep(0.2)
    return not _is_running(pid)


def _port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        # On Windows SO_REUSEADDR lets a second program bind a port that is in use.
        option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        s.setsockopt(socket.SOL_SOCKET, option, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _wait_port_available(host: str, port: int, timeout: float = 5.0) -> bool:
    # After killing a process, Windows can take a beat to release its listening
    # socket even though the process itself is confirmed gone (see _wait_for_stop).
    # A single _port_available() check right after `stop` can false-positive as
    # "in use" during a `restart`; poll briefly instead of checking once.
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_available(host, port):
            return True
        time.sleep(0.2)
    return _port_available(host, port)


def _local_url(settings: Settings) -> str:
    """Where this computer reaches the app. 0.0.0.0 means "every address": Windows can't open it."""
    host = "127.0.0.1" if settings.web_host in ("", "0.0.0.0", "::") else settings.web_host
    return f"http://{host}:{settings.web_port}"


def _answers(settings: Settings) -> bool:
    """True when an InvestApp, of any version, answers on the port."""
    try:
        # No proxy: one set up in Windows would otherwise get this request too.
        with build_opener(ProxyHandler({})).open(f"{_local_url(settings)}/health", timeout=2) as r:
            data = json.load(r)
        return isinstance(data, dict) and data.get("status") == "ok" and "provider" in data
    except (OSError, http.client.HTTPException, ValueError):
        return False


def _wait_ready(settings: Settings, proc: subprocess.Popen, timeout: float = 120.0) -> bool:
    # The first start after an install can take a minute while Windows scans the new files.
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        if _answers(settings):
            return True
        time.sleep(0.3)
    return False


def _get_pid_on_port(port: int) -> int | None:
    """Windows: find the PID listening on a TCP port via netstat."""
    if os.name != "nt":
        return None
    result = subprocess.run(
        ["netstat", "-ano", "-p", "tcp"],
        check=False, capture_output=True, text=True, errors="replace", creationflags=_NO_WINDOW,
    )
    return _listener_in(result.stdout, port)


def _listener_in(netstat: str, port: int) -> int | None:
    for line in netstat.splitlines():
        parts = line.split()
        # A listening socket has no other side. The state's name is translated in some Windows
        # languages, so it can't be used.
        if (len(parts) >= 5 and parts[0] == "TCP" and parts[1].endswith(f":{port}")
                and parts[2] in ("0.0.0.0:0", "[::]:0") and parts[-1].isdigit()):
            return int(parts[-1])
    return None


def _server_pid(state: dict, port: int) -> int:
    """The recorded server if it still runs, else 0. After a restart of the computer its number
    can belong to any other program, which must be neither trusted nor stopped."""
    pid = int(state.get("pid") or 0)
    if not _is_running(pid):
        return 0
    if os.name == "nt":
        return pid if _get_pid_on_port(int(state.get("port") or port)) == pid else 0
    ps = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                        check=False, capture_output=True, text=True, errors="replace")
    return pid if "investapp.app" in ps.stdout else 0


def _code_stamp() -> str:
    """Changes when an update brings new files. A running server keeps its old code but would read
    the new page templates, and the two don't fit together."""
    files = [p for p in Path(__file__).parent.rglob("*") if p.suffix in (".py", ".html", ".css")]
    return f"{len(files)}-{max(p.stat().st_mtime_ns for p in files)}"


def _tail_log(lines: int = 20) -> str:
    if not LOG_FILE.exists():
        return "(no log file yet)"
    text = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(text[-lines:]) if text else "(log is empty)"


# ── Commands ─────────────────────────────────────────────────────────────────

def cmd_start() -> int:
    settings = get_settings()
    state = _load_state()

    existing_pid = _server_pid(state, settings.web_port)
    if existing_pid and state.get("code") == _code_stamp():
        print(f"Already running (pid {existing_pid}).")
        print(f"Open: {_local_url(settings)}")
        return 0
    if existing_pid:
        print("InvestApp has been updated since it was started. Restarting it.")
        cmd_stop()

    if not _wait_port_available(settings.web_host, settings.web_port):
        if _answers(settings):
            print("Another copy of InvestApp is running, perhaps from a different folder.")
            print("  Run: investapp stop" + ("" if os.name == "nt" else "   (in that folder)"))
        else:
            print(f"Port {settings.web_port} is used by another program.")
            print("  Close it, or set INVESTAPP_WEB_PORT in a .env file to another number.")
        return 1

    init_db()
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Windows would write the log in its own code page and fail on other characters. An option,
    # because the Python inside the Windows installer ignores environment variables.
    cmd = [sys.executable, "-X", "utf8", "-m", "investapp.app"]
    kwargs: dict = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                          | getattr(subprocess, "DETACHED_PROCESS", 0)
                          | getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        if os.name == "nt"
        else {"start_new_session": True}
    )

    code = _code_stamp()
    with LOG_FILE.open("a", encoding="utf-8") as log:
        proc = subprocess.Popen(
            cmd,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            **kwargs,
        )

    print("Starting... ", end="", flush=True)
    if not _wait_ready(settings, proc):
        proc.terminate()
        print("failed.")
        print("Check the log:")
        print(_tail_log(30))
        return 1
    print("ready.")

    pid = _get_pid_on_port(settings.web_port) or proc.pid
    _save_state({"pid": pid, "port": settings.web_port, "started_at": _utc_now(),
                 "code": code, "log": str(LOG_FILE)})
    print(f"Open: {_local_url(settings)}")
    print("Stop: investapp stop   |   Logs: investapp logs")
    return 0


def cmd_stop() -> int:
    settings = get_settings()
    pid = _server_pid(_load_state(), settings.web_port)

    # No usable record: take the process on the web port, but only when it is an InvestApp.
    if not pid and _answers(settings):
        pid = _get_pid_on_port(settings.web_port) or 0

    if pid:
        _terminate(pid)
        if not _wait_for_stop(pid):
            _force_kill(pid)
            _wait_for_stop(pid, timeout=3)
        print("Stopped.")
    elif _answers(settings):
        print("InvestApp is running, but it was started from another folder. Stop it there.")
        return 1
    else:
        print("InvestApp is not running.")

    _clear_state()
    return 0


def cmd_status() -> int:
    settings = get_settings()
    state = _load_state()
    if not state:
        print("Not running (no state file).")
        return 1

    pid = _server_pid(state, settings.web_port)
    print(f"Status : {'running' if pid else 'stopped (crashed, or the computer was restarted)'}")
    print(f"PID    : {pid or '-'}")
    print(f"URL    : {_local_url(settings)}")
    print(f"Log    : {state.get('log', LOG_FILE)}")
    return 0 if pid else 1


def cmd_restart() -> int:
    if cmd_stop() != 0:
        return 1
    return cmd_start()


def cmd_logs(lines: int = 40) -> int:
    print(_tail_log(lines))
    return 0


def cmd_open() -> int:
    import webbrowser
    rc = cmd_start()  # says so when it already runs
    if rc != 0:
        return rc

    webbrowser.open(_local_url(get_settings()))
    return 0


def cmd_backup() -> int:
    from investapp.services.db_backup import create_backup
    print(create_backup(keep=max(get_settings().db_backup_keep, 7)))
    return 0


def cmd_trading_reset() -> int:
    from investapp.services.trading import controls
    from investapp.storage import init_db
    init_db()
    print(controls.reset())
    print("The level is now at most Ask first, and trading is paused.")
    return 0


# ── CLI ───────────────────────────────────────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="investapp",
        description="Manage the InvestApp web server.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  investapp start      # start in background\n"
            "  investapp open       # start + open browser\n"
            "  investapp logs       # tail the log\n"
            "  investapp stop       # stop\n"
        ),
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("start",   help="Start the server in the background.")
    sub.add_parser("stop",    help="Stop the server.")
    sub.add_parser("status",  help="Show whether the server is running.")
    sub.add_parser("restart", help="Restart the server.")
    logs_p = sub.add_parser("logs", help="Print the last lines of the server log.")
    logs_p.add_argument("-n", type=int, default=40, metavar="N", help="Number of lines (default 40).")
    sub.add_parser("open",    help="Start (if needed) then open the dashboard in a browser.")
    sub.add_parser("backup",  help="Write a full database copy without keys or passwords.")
    sub.add_parser("trading-reset", help="Remove a forgotten trading password, or a damaged trading log.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "start":
        return cmd_start()
    if args.command == "stop":
        return cmd_stop()
    if args.command == "status":
        return cmd_status()
    if args.command == "restart":
        return cmd_restart()
    if args.command == "logs":
        return cmd_logs(args.n)
    if args.command == "open":
        return cmd_open()
    if args.command == "backup":
        return cmd_backup()
    if args.command == "trading-reset":
        return cmd_trading_reset()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
