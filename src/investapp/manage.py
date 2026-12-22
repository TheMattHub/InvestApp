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
import json
import os
import signal
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import UTC, datetime
from urllib.error import URLError
from urllib.request import urlopen

from investapp.config import PROJECT_ROOT, get_settings
from investapp.storage import init_db

STATE_FILE = PROJECT_ROOT / "data" / "runtime" / "services.json"
LOG_FILE   = PROJECT_ROOT / "data" / "logs" / "web.log"

if os.name == "nt":
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _PROCESS_QUERY = 0x1000
    _PROCESS_TERM  = 0x0001
    _STILL_ACTIVE  = 259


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
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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


def _wait_ready(host: str, port: int, timeout: float = 30.0) -> bool:
    url = f"http://{host}:{port}/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urlopen(url, timeout=1) as r:
                if r.status == 200:
                    return True
        except (OSError, URLError):
            time.sleep(0.3)
    return False


def _get_pid_on_port(port: int) -> int | None:
    """Windows: find the PID listening on a TCP port via netstat."""
    result = subprocess.run(
        ["netstat", "-ano", "-p", "tcp"],
        check=False, capture_output=True, text=True,
    )
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "TCP" and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                pass
    return None


def _tail_log(lines: int = 20) -> str:
    if not LOG_FILE.exists():
        return "(no log file yet)"
    text = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(text[-lines:]) if text else "(log is empty)"


# ── Commands ─────────────────────────────────────────────────────────────────

def cmd_start() -> int:
    init_db()
    settings = get_settings()
    state = _load_state()

    existing_pid = state.get("pid")
    if existing_pid and _is_running(int(existing_pid)):
        print(f"Already running (pid {existing_pid}).")
        print(f"Open: http://{settings.web_host}:{settings.web_port}")
        return 0

    if not _wait_port_available(settings.web_host, settings.web_port):
        squatter = _get_pid_on_port(settings.web_port)
        hint = f"  Run: investapp stop   (will kill pid {squatter})" if squatter else "  Run: investapp stop"
        print(f"Port {settings.web_port} is already in use.")
        print(hint)
        return 1

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "investapp.app"]
    kwargs: dict = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                          | getattr(subprocess, "DETACHED_PROCESS", 0)
                          | getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        if os.name == "nt"
        else {"start_new_session": True}
    )

    with LOG_FILE.open("a", encoding="utf-8") as log:
        proc = subprocess.Popen(
            cmd,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            **kwargs,
        )

    print("Starting… ", end="", flush=True)
    if not _wait_ready(settings.web_host, settings.web_port):
        print("failed.")
        print("Check the log:")
        print(_tail_log(30))
        return 1
    print("ready.")

    pid = proc.pid
    if os.name == "nt":
        pid = _get_pid_on_port(settings.web_port) or proc.pid

    _save_state({"pid": pid, "started_at": _utc_now(), "log": str(LOG_FILE)})
    print(f"Open: http://{settings.web_host}:{settings.web_port}")
    print("Stop: investapp stop   |   Logs: investapp logs")
    return 0


def cmd_stop() -> int:
    settings = get_settings()
    state = _load_state()
    pid = int(state.get("pid", 0)) if state else 0

    # If no state (or stale state), fall back to the process owning the web port.
    if not _is_running(pid):
        pid = _get_pid_on_port(settings.web_port) or 0

    if pid and _is_running(pid):
        _terminate(pid)
        if not _wait_for_stop(pid):
            _force_kill(pid)
            _wait_for_stop(pid, timeout=3)
        print("Stopped.")
    else:
        print("Nothing running on port", settings.web_port)

    _clear_state()
    return 0


def cmd_status() -> int:
    settings = get_settings()
    state = _load_state()
    if not state:
        print("Not running (no state file).")
        return 1

    pid = int(state.get("pid", 0))
    running = _is_running(pid)
    status = "running" if running else "stopped (crashed?)"
    print(f"Status : {status}")
    print(f"PID    : {pid}")
    print(f"URL    : http://{settings.web_host}:{settings.web_port}")
    print(f"Log    : {state.get('log', LOG_FILE)}")
    return 0 if running else 1


def cmd_restart() -> int:
    cmd_stop()
    return cmd_start()


def cmd_logs(lines: int = 40) -> int:
    print(_tail_log(lines))
    return 0


def cmd_open() -> int:
    import webbrowser
    settings = get_settings()
    url = f"http://{settings.web_host}:{settings.web_port}"

    state = _load_state()
    pid = int(state.get("pid", 0)) if state else 0
    if not _is_running(pid):
        rc = cmd_start()
        if rc != 0:
            return rc

    webbrowser.open(url)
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
