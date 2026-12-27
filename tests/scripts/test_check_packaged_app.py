"""Check how the packaged app is judged. CI runs the script with the real build."""

import sys
from pathlib import Path

import pytest

from scripts import check_packaged_app

outside_connections = check_packaged_app.outside_connections
problem_of = check_packaged_app.problem_of
QT = "Qt6121QWindowIcon"


def test_only_the_window_of_the_app_passes() -> None:
    assert problem_of([]) == ""
    assert problem_of([(1, QT, "Other")]) == ""
    assert problem_of([(1, QT, "DLX Tray")]) is None
    broken = problem_of([(1, QT, "DLX Tray"), (2, "#32770", "Unhandled exception in script")])
    assert broken == "another window is open: Unhandled exception in script"


def test_connections_beyond_this_computer_are_found() -> None:
    netstat = """
  Proto  Local Address          Foreign Address        State           PID
  TCP    127.0.0.1:50000        127.0.0.1:50001        ESTABLISHED     77
  TCP    0.0.0.0:50000          0.0.0.0:0              LISTENING       77
  TCP    10.0.0.2:50002         192.0.2.7:443          ESTABLISHED     77
  TCP    10.0.0.2:50003         192.0.2.8:443          ESTABLISHED     177
  TCP    [2001:db8::1]:50004    [2001:db8::2]:443      ESTABLISHED     77
  TCP    [::1]:50005            [::1]:50006            ESTABLISHED     77
"""
    assert outside_connections(netstat, 77) == ["192.0.2.7:443", "[2001:db8::2]:443"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
@pytest.mark.parametrize("ends", [True, False])
def test_an_app_without_a_window_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ends: bool
) -> None:
    monkeypatch.setattr(check_packaged_app, "WAIT_SECONDS", 20 if ends else 1)
    real = check_packaged_app.subprocess.Popen
    code = "raise SystemExit(3)" if ends else "import time; time.sleep(60)"

    def popen(command: list[str], **options: object) -> object:
        if command[0] == "app.exe":
            env = options["env"]
            assert isinstance(env, dict)
            # Without them the app would read the keys of the user.
            assert env["DLX_DEEPL_API_KEY"] == "invented:fx"
            assert env["DLX_GEMINI_FREE_KEY"] and env["DLX_GEMINI_PAID_KEY"]
            command = [sys.executable, "-c", code]
        return real(command, **options)  # pyright: ignore[reportCallIssue, reportArgumentType]

    monkeypatch.setattr(check_packaged_app.subprocess, "Popen", popen)
    problem = check_packaged_app.check(Path("app.exe"))
    assert problem == (
        "the app ended with code 3" if ends else "no window that answers appeared in 1 s"
    )
