"""What the Start menu entries and the Windows installer run: `pythonw -m investapp.windows_app`.

There is no console, so anything the person must know is shown in a window.

  open     start InvestApp if needed and open it in the browser
  start    the same without the browser (when signing in to Windows)
  stop     stop it
  release  used by the installer: stop the copy it is about to replace or remove
  backup   used by the installer before an update: save a copy of the records
"""

import contextlib
import ctypes
import io
import os
import sys
import threading
import webbrowser
from collections.abc import Callable

from investapp import manage
from investapp.config import get_settings, resolve_path

_TITLE = "InvestApp"
_ERROR, _QUESTION, _INFO = 0x10, 0x24, 0x40  # MessageBox icons; the question has Yes and No
_FRONT = 0x10000
_YES = 6


def _message(text: str, kind: int) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, _TITLE, kind | _FRONT)


@contextlib.contextmanager
def _one_at_a_time():
    """A second double-click waits for the first, then finds InvestApp running."""
    if os.name != "nt":
        yield
        return
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel32.CreateMutexW(None, False, "Local\\InvestAppLauncher"))
    kernel32.WaitForSingleObject(handle, 180_000)
    try:
        yield
    finally:
        kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)


def _show_until(done: threading.Event, text: str) -> None:
    """A small window with one line of text, until `done`."""
    from ctypes import wintypes

    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]

    width, height = 520, 120
    left = (user32.GetSystemMetrics(0) - width) // 2
    top = (user32.GetSystemMetrics(1) - height) // 2
    # WS_EX_TOPMOST | WS_EX_TOOLWINDOW; WS_POPUP | WS_VISIBLE | WS_BORDER | SS_CENTER | SS_CENTERIMAGE
    window = user32.CreateWindowExW(0x8 | 0x80, "STATIC", text,
                                    0x80000000 | 0x10000000 | 0x800000 | 0x1 | 0x200,
                                    left, top, width, height, None, None, None, None)
    font = gdi32.CreateFontW(-18, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
    user32.SendMessageW(window, 0x30, font or 0, 1)  # WM_SETFONT
    message = wintypes.MSG()
    while not done.wait(0.05):
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            user32.DispatchMessageW(ctypes.byref(message))
    user32.DestroyWindow(window)
    gdi32.DeleteObject(font)


def _run(command: Callable[[], int], waiting: str = "") -> tuple[int, str]:
    """Run a command of `manage`: its exit code, and what it would have printed."""
    out = io.StringIO()
    result: list[int] = []
    done = threading.Event()

    def work() -> None:
        try:
            result.append(command())
        except Exception as exc:
            out.write(f"{type(exc).__name__}: {exc}")
        finally:
            done.set()

    with contextlib.redirect_stdout(out):
        thread = threading.Thread(target=work)
        thread.start()
        if waiting and os.name == "nt" and not done.wait(0.6):
            _show_until(done, waiting)
        thread.join()
    return (result[0] if result else 1), out.getvalue().strip()


def _own_server() -> int:
    return manage._server_pid(manage._load_state(), get_settings().web_port)


def _start() -> int:
    if not _own_server() and manage._answers(get_settings()):
        answer = _message(
            "Another copy of InvestApp is already running on this computer. It has its own records.\n\n"
            "Stop it and open this one?", _QUESTION)
        if answer != _YES:
            return 1
        code, said = _run(manage.cmd_stop)
        if code:
            _message(f"The other copy could not be stopped.\n\n{said}", _ERROR)
            return code
    code, said = _run(manage.cmd_start, "InvestApp is starting. The first time can take a minute.")
    if code:
        _message(f"InvestApp could not start.\n\n{said[-1200:]}\n\nFull log: {manage.LOG_FILE}", _ERROR)
    return code


def cmd_open() -> int:
    code = _start()
    if code == 0:
        webbrowser.open(manage._local_url(get_settings()))
    return code


def cmd_stop() -> int:
    code, said = _run(manage.cmd_stop)
    _message("InvestApp is stopped. Alerts and reminders wait until you open it again."
             if code == 0 else said, _INFO if code == 0 else _ERROR)
    return code


def cmd_release() -> int:
    """Only this copy's own server: one started from another folder is not ours to stop."""
    return _run(manage.cmd_stop)[0] if _own_server() else 0


def cmd_backup() -> int:
    if not resolve_path(get_settings().database_path).exists():
        return 0
    return _run(manage.cmd_backup)[0]


_COMMANDS = {"open": cmd_open, "start": _start, "stop": cmd_stop,
             "release": cmd_release, "backup": cmd_backup}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = _COMMANDS.get(args[0] if args else "open")
    if command is None:
        return 2
    with _one_at_a_time():
        return command()


if __name__ == "__main__":
    raise SystemExit(main())
