"""Open the packaged app with an invented profile and check that its window works.

The app gets a DLX server on this computer that counts the texts, so nothing reaches DLX, DeepL or
Google. The bundled ``deeplx.exe`` does not run. Invented keys keep the app away from the ones in
Windows Credential Manager.

It checks only the main window. The windows for the screen, a selection, an update and a backup load
later, and a connection that lasts less than a moment can be missed.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

TITLE = "DLX Tray"
WAIT_SECONDS = 60.0
# A window that breaks after its first frame must not pass.
STEADY_SECONDS = 5.0
_WM_NULL = 0
_SMTO_ABORTIFHUNG = 2


class _Server(ThreadingHTTPServer):
    texts = 0


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        assert isinstance(self.server, _Server)
        self.server.texts += 1
        self.send_error(503)

    def log_message(self, format: str, *args: object) -> None:
        pass


def windows_of(pid: int) -> list[tuple[int, str, str]]:
    """The visible windows of a process as handle, class and title."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found: list[tuple[int, str, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(handle: int, _parameter: int) -> bool:
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(wintypes.HWND(handle)):
            texts = []
            for read in (user32.GetClassNameW, user32.GetWindowTextW):
                buffer = ctypes.create_unicode_buffer(256)
                read(wintypes.HWND(handle), buffer, 256)
                texts.append(buffer.value)
            found.append((handle, texts[0], texts[1]))
        return True

    user32.EnumWindows(collect, 0)
    return found


def answers(handle: int) -> bool:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    result = ctypes.c_size_t()
    return bool(
        user32.SendMessageTimeoutW(
            wintypes.HWND(handle), _WM_NULL, 0, 0, _SMTO_ABORTIFHUNG, 5000, ctypes.byref(result)
        )
    )


def outside_connections(netstat: str, pid: int) -> list[str]:
    """The addresses beyond this computer that a process talks to."""
    found = re.findall(rf"^\s*TCP\s+\S+\s+(\S+)\s+\S+\s+{pid}\s*$", netstat, re.MULTILINE)
    return [name for name in found if not name.startswith(("127.", "[::1]", "0.0.0.0:", "[::]:"))]


def problem_of(windows: list[tuple[int, str, str]]) -> str | None:
    """What is wrong with the windows of the app. An empty text means that there is none yet."""
    strange = [title or kind for _, kind, title in windows if not kind.startswith("Qt")]
    if strange:
        return f"another window is open: {', '.join(strange)}"
    return None if any(title.startswith(TITLE) for _, _, title in windows) else ""


def check(executable: Path) -> str | None:
    """Return what is wrong with the app, or nothing."""
    with (
        tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile,
        _Server(("127.0.0.1", 0), _Handler) as server,
    ):
        Thread(target=server.serve_forever, daemon=True).start()
        data = Path(profile) / TITLE
        data.mkdir()
        settings = {"settings_version": 3, "ui_language": "en", "check_updates": False}
        (data / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        env = {name: value for name, value in os.environ.items() if not name.startswith("DLX_")}
        env |= {
            "APPDATA": profile,
            "DLX_DEEPLX_URL": f"http://127.0.0.1:{server.server_port}",
            "DLX_DEEPLX_TOKEN": "invented",
            "DLX_DEEPL_API_KEY": "invented:fx",
            "DLX_GEMINI_FREE_KEY": "invented-free",
            "DLX_GEMINI_PAID_KEY": "invented-paid",
        }
        app = subprocess.Popen([str(executable)], env=env, cwd=profile)
        try:
            problem = _watch(app)
        finally:
            app.kill()
            app.wait()
            server.shutdown()
        if problem is None and server.texts:
            problem = f"the app sent {server.texts} texts without a click"
        log = data / "logs" / "dlx-tray.log"
        if problem is not None and log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
        return problem


def _watch(app: subprocess.Popen[bytes]) -> str | None:
    deadline = time.monotonic() + WAIT_SECONDS
    steady_since: float | None = None
    problem: str | None = ""
    while time.monotonic() < deadline:
        if app.poll() is not None:
            return f"the app ended with code {app.returncode}"
        windows = windows_of(app.pid)
        problem = problem_of(windows)
        if problem:
            return problem
        netstat = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, check=True
        ).stdout
        outside = outside_connections(netstat, app.pid)
        if outside:
            return f"the app talks to {', '.join(outside)}"
        if problem is None and all(answers(handle) for handle, _, _ in windows):
            steady_since = steady_since or time.monotonic()
            if time.monotonic() - steady_since >= STEADY_SECONDS:
                return None
        else:
            steady_since = None
        time.sleep(0.25)
    return f"no window that answers appeared in {WAIT_SECONDS:g} s"


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check_packaged_app.py EXE", file=sys.stderr)
        return 2
    problem = check(Path(sys.argv[1]).resolve())
    if problem is not None:
        print(f"The packaged app does not work: {problem}", file=sys.stderr)
        return 1
    print("OK: the packaged app shows its window")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
