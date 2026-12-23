"""Updates against a loopback server that stands in for GitHub."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from threading import Event, Timer
from time import monotonic
from unittest.mock import Mock

import httpx
import pytest

from dlx_tray.services import updates
from dlx_tray.services.updates import (
    CHECK_INTERVAL,
    MAX_NOTES,
    Problem,
    Release,
    UpdateCancelledError,
    UpdateError,
    Updates,
    parse_notes,
    parse_version,
)
from tests.fakes.fake_github import LATEST, FakeGitHub


@pytest.fixture(autouse=True)
def temporary_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def make(tmp_path: Path, fake_github: FakeGitHub) -> Callable[..., Updates]:
    def make(*, current: str = "4.2.0", clock: Callable[[], float] = lambda: 1000.0) -> Updates:
        return Updates(
            tmp_path / "updates.json", address=fake_github.url, current=current, clock=clock
        )

    return make


def _problem(work: Callable[[], object]) -> Problem:
    with pytest.raises(UpdateError) as caught:
        work()
    return caught.value.problem


def test_check_finds_a_newer_release_and_sends_nothing_else(
    make: Callable[..., Updates], fake_github: FakeGitHub
) -> None:
    release = make().check(Event())
    assert release is not None and release.installable
    assert release.version == "9.8.7" and release.installer == "DLX-Tray-Setup-9.8.7.exe"
    assert release.notes == {
        "en": ["First new thing on two lines.", "Second thing."],
        "uk": ["Перша новина."],
    }
    assert release.page == "https://github.com/zrumyk/DLX-Tray/releases/tag/v9.8.7"
    ((path, headers),) = fake_github.requests
    assert path == LATEST
    assert {name.lower() for name in headers} == {
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "user-agent",
    }
    assert headers["User-Agent"] == "DLX-Tray"


@pytest.mark.parametrize("current", ["9.8.7", "9.10.0", "10.0.0", "9.8.7.dev1"])
def test_same_newer_or_unknown_version_is_not_offered(
    make: Callable[..., Updates], current: str
) -> None:
    assert make(current=current).check(Event()) is None


@pytest.mark.parametrize(
    "change",
    [
        {"draft": True},
        {"prerelease": True},
        {"tag_name": "nightly"},
        {"tag_name": "v9.8.7-rc1"},
        {"tag_name": "9.8.7"},
        {"tag_name": "v9.8.7/../../x"},
    ],
)
def test_other_releases_are_ignored(
    make: Callable[..., Updates], fake_github: FakeGitHub, change: dict[str, object]
) -> None:
    fake_github.release |= change
    assert make().check(Event()) is None


@pytest.mark.parametrize(
    "change",
    [
        {"name": "other.exe"},
        {"digest": None},
        {"digest": "sha1:" + "a" * 40},
        {"digest": "sha256:" + "A" * 64},
        {"size": 0},
        {"size": True},
        {"size": 10**12},
        {"state": "starter"},
    ],
)
def test_release_without_a_checked_installer_downloads_nothing(
    make: Callable[..., Updates], fake_github: FakeGitHub, change: dict[str, object]
) -> None:
    fake_github.asset |= change
    known = make()
    release = known.check(Event())
    assert release is not None and not release.installable
    problem = _problem(lambda: known.download(release, Mock(), Event()))
    assert problem is Problem.NOT_INSTALLABLE
    assert fake_github.paths == [LATEST]


def test_state_survives_a_restart(make: Callable[..., Updates], fake_github: FakeGitHub) -> None:
    now = [5000.0]
    first = make(clock=lambda: now[0])
    assert first.is_due and first.available is None
    found = first.check(Event())

    again = make(clock=lambda: now[0])
    assert again.available == found and again.succeeded_at == 5000.0
    now[0] += CHECK_INTERVAL - 1
    assert not again.is_due
    now[0] += 1
    assert again.is_due
    # The clock was set back.
    now[0] = 10.0
    assert again.is_due
    # After the update the same release is nothing new.
    assert make(current="9.8.7").available is None
    assert fake_github.paths == [LATEST]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[]",
        '{"answered_at": "x", "succeeded_at": null, "release": null, "folder": ""}',
        '{"answered_at": 1, "succeeded_at": 1, "release": {"version": "x", "size": 1,'
        ' "sha256": "", "notes": {}}, "folder": ""}',
        '{"answered_at": 1, "succeeded_at": 1, "release": {"version": "9.8.7", "size": 1,'
        ' "sha256": "", "notes": []}, "folder": ""}',
    ],
)
def test_damaged_state_is_ignored(
    make: Callable[..., Updates], tmp_path: Path, content: str
) -> None:
    (tmp_path / "updates.json").write_text(content, encoding="utf-8")
    known = make()
    assert known.is_due and known.available is None


def test_unwritable_state_does_not_stop_the_check(tmp_path: Path, fake_github: FakeGitHub) -> None:
    known = Updates(tmp_path / "missing" / "state", address=fake_github.url, current="1.0.0")
    assert known.check(Event()) is not None
    assert not known.is_due


@pytest.mark.parametrize(
    ("status", "headers", "problem"),
    [
        (429, {}, Problem.RATE_LIMITED),
        (403, {"X-RateLimit-Remaining": "0"}, Problem.RATE_LIMITED),
        (403, {"Retry-After": "60"}, Problem.RATE_LIMITED),
        (403, {}, Problem.UNEXPECTED),
        (404, {}, Problem.UNEXPECTED),
        (500, {}, Problem.UNEXPECTED),
        (302, {"Location": "https://example.org/"}, Problem.UNEXPECTED),
    ],
)
def test_an_error_answer_counts_as_the_check_of_the_day(
    make: Callable[..., Updates],
    fake_github: FakeGitHub,
    status: int,
    headers: dict[str, str],
    problem: Problem,
) -> None:
    known = make()
    fake_github.status, fake_github.headers = status, headers
    assert _problem(lambda: known.check(Event())) is problem
    assert not known.is_due and known.succeeded_at is None
    assert len(fake_github.requests) == 1


def test_no_connection_is_not_a_check(tmp_path: Path) -> None:
    known = Updates(tmp_path / "state", address="http://127.0.0.1:1", current="1.0.0")
    assert _problem(lambda: known.check(Event())) is Problem.OFFLINE
    assert known.is_due


@pytest.mark.parametrize("release", [{"tag_name": 1}, {"tag_name": None}])
def test_unexpected_answer(
    make: Callable[..., Updates], fake_github: FakeGitHub, release: dict[str, object]
) -> None:
    fake_github.release = release
    assert _problem(lambda: make().check(Event())) is Problem.UNEXPECTED


def test_download_is_checked_and_removed_later(
    make: Callable[..., Updates], fake_github: FakeGitHub, temporary_folder: Path
) -> None:
    known = make()
    release = known.check(Event())
    assert release is not None
    fake_github.redirect = f"{fake_github.url}/file?signature=1"
    report = Mock()
    path = known.download(release, report, Event())
    assert path.name == release.installer and path.read_bytes() == fake_github.installer
    assert report.call_args.args == (release.size,)
    assert all("Cookie" not in headers for _path, headers in fake_github.requests)

    restarted = make(current="9.8.7")
    assert restarted.has_leftovers
    restarted.remove_leftovers()
    assert not restarted.has_leftovers and not list(temporary_folder.iterdir())


def test_leftovers_outside_the_temporary_folder_are_kept(
    make: Callable[..., Updates], tmp_path: Path
) -> None:
    precious = tmp_path / "dlx-tray-update-mine"
    precious.mkdir()
    state = {"answered_at": None, "succeeded_at": None, "release": None, "folder": str(precious)}
    (tmp_path / "updates.json").write_text(json.dumps(state), encoding="utf-8")
    known = make()
    known.remove_leftovers()
    assert precious.is_dir() and not known.has_leftovers


@pytest.mark.parametrize(
    ("spoil", "problem"),
    [
        (lambda server: setattr(server, "installer", b"x" * len(server.installer)), "mismatch"),
        (lambda server: setattr(server, "installer", server.installer[:-1]), "mismatch"),
        (lambda server: setattr(server, "installer", server.installer + b"x"), "mismatch"),
        (lambda server: setattr(server, "drop", True), "offline"),
        (lambda server: setattr(server, "status", 404), "unexpected"),
        (lambda server: setattr(server, "redirect", "https://example.org/x.exe"), "unexpected"),
        (lambda server: setattr(server, "redirect", server.url + "/again"), "unexpected"),
    ],
)
def test_a_failed_download_leaves_no_file(
    make: Callable[..., Updates],
    fake_github: FakeGitHub,
    temporary_folder: Path,
    spoil: Callable[[FakeGitHub], None],
    problem: str,
) -> None:
    known = make()
    release = known.check(Event())
    assert release is not None
    spoil(fake_github)
    assert _problem(lambda: known.download(release, Mock(), Event())).value == problem
    assert not list(temporary_folder.iterdir()) and not known.has_leftovers


def test_full_disk(
    make: Callable[..., Updates], monkeypatch: pytest.MonkeyPatch, temporary_folder: Path
) -> None:
    known = make()
    release = known.check(Event())
    assert release is not None
    monkeypatch.setattr(Path, "open", Mock(side_effect=OSError(28, "full")))
    assert _problem(lambda: known.download(release, Mock(), Event())) is Problem.DISK
    monkeypatch.setattr(tempfile, "mkdtemp", Mock(side_effect=OSError(28, "full")))
    assert _problem(lambda: known.download(release, Mock(), Event())) is Problem.DISK
    assert not list(temporary_folder.iterdir())


def test_cancel_stops_a_download_soon(
    make: Callable[..., Updates], fake_github: FakeGitHub, temporary_folder: Path
) -> None:
    known = make()
    release = known.check(Event())
    assert release is not None
    fake_github.gate.clear()
    cancel = Event()
    Timer(0.2, cancel.set).start()
    started = monotonic()
    with pytest.raises(UpdateCancelledError):
        known.download(release, Mock(), cancel)
    assert monotonic() - started < 3
    assert not list(temporary_folder.iterdir())


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://github.com/zrumyk/DLX-Tray/x", True),
        ("https://release-assets.githubusercontent.com/x?y", True),
        ("http://github.com/x", False),
        ("https://github.com:8443/x", False),
        ("https://user@github.com/x", False),
        ("https://github.com.example.org/x", False),
        ("https://evilgithubusercontent.com/x", False),
        ("https://127.0.0.1/x", False),
    ],
)
def test_only_github_may_send_the_installer(tmp_path: Path, url: str, allowed: bool) -> None:
    assert Updates(tmp_path / "state")._allowed(httpx.URL(url)) is allowed


def test_another_address_must_be_local(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="this computer"):
        Updates(tmp_path / "state", address="https://example.org")


# ---------------------------------------------------------------- Setup


@pytest.fixture
def downloaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Updates, Path, Release]:
    monkeypatch.setattr(sys, "executable", str(tmp_path / "DLX Tray" / "DLX Tray.exe"))
    path = tmp_path / "setup.exe"
    path.write_bytes(b"setup")
    digest = hashlib.sha256(b"setup").hexdigest()
    return Updates(tmp_path / "state"), path, Release("9.8.7", 5, digest)


def test_setup_starts_without_the_environment_of_the_app(
    downloaded: tuple[Updates, Path, Release], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32":
        pytest.skip("Setup runs only on Windows")
    known, path, release = downloaded
    folder = tmp_path / "DLX Tray"
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", str(folder / "_internal"))
    monkeypatch.setenv("PATH", os.pathsep.join([str(folder / "_internal"), r"C:\Windows"]))
    path.with_name("ready").touch()
    start = Mock()
    monkeypatch.setattr(subprocess, "Popen", start)
    known.start_setup(path, release, "uk", Event())
    command, options = start.call_args.args[0], start.call_args.kwargs
    assert command == [
        str(path),
        "/SILENT",
        "/NORESTART",
        "/NOCLOSEAPPLICATIONS",
        f"/UPDATE={path.with_name('ready')}",
        "/LANG=ukrainian",
        f"/DIR={folder}",
    ]
    assert path.with_name("go").exists()
    assert options["env"]["PATH"] == r"C:\Windows"
    assert not any(name.startswith("_PYI_") for name in options["env"])


def test_changed_missing_or_blocked_installer_is_not_started(
    downloaded: tuple[Updates, Path, Release], monkeypatch: pytest.MonkeyPatch
) -> None:
    known, path, release = downloaded
    start = Mock(side_effect=OSError(225, "virus"))
    monkeypatch.setattr(subprocess, "Popen", start)
    assert _problem(lambda: known.start_setup(path, release, "en", Event())) is Problem.BLOCKED
    start.reset_mock()
    path.write_bytes(b"other")
    assert _problem(lambda: known.start_setup(path, release, "en", Event())) is Problem.MISMATCH
    path.unlink()
    assert _problem(lambda: known.start_setup(path, release, "en", Event())) is Problem.BLOCKED
    start.assert_not_called()


@pytest.mark.parametrize("outcome", ["ends", "hangs", "cancelled"])
def test_app_stays_when_setup_does_not_report(
    downloaded: tuple[Updates, Path, Release], monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    known, path, release = downloaded
    process, cancel = Mock(), Event()
    process.poll.return_value = 1 if outcome == "ends" else None
    monkeypatch.setattr(updates, "_start_detached", Mock(return_value=process))
    monkeypatch.setattr(updates, "_SETUP_TIMEOUT", 0.1 if outcome == "hangs" else 60)
    if outcome == "cancelled":
        cancel.set()
        with pytest.raises(UpdateCancelledError):
            known.start_setup(path, release, "en", cancel)
    else:
        problem = _problem(lambda: known.start_setup(path, release, "en", cancel))
        assert problem is Problem.BLOCKED
    process.kill.assert_called_once()
    assert not path.with_name("go").exists()


def test_setup_gets_its_permission_after_a_late_report(
    downloaded: tuple[Updates, Path, Release], monkeypatch: pytest.MonkeyPatch
) -> None:
    known, path, release = downloaded
    code = "import pathlib, sys, time; time.sleep(0.3); pathlib.Path(sys.argv[1]).touch()"
    process = subprocess.Popen([sys._base_executable, "-c", code, path.with_name("ready")])  # type: ignore[attr-defined]
    monkeypatch.setattr(updates, "_start_detached", Mock(return_value=process))
    process.poll = Mock(return_value=None)
    known.start_setup(path, release, "en", Event())
    assert path.with_name("go").exists()
    process.wait()


def test_cancel_does_not_wait_for_a_name_lookup(
    make: Callable[..., Updates], monkeypatch: pytest.MonkeyPatch
) -> None:
    release = Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_options: release.wait(10))
    known, cancel = make(), Event()
    known._test_address = "http://localhost:1"
    Timer(0.2, cancel.set).start()
    started = monotonic()
    with pytest.raises(UpdateCancelledError):
        known.check(cancel)
    release.set()
    assert monotonic() - started < 3


# ---------------------------------------------------------------- Texts


def test_notes_are_short_plain_points() -> None:
    body = "## English\n" + "\n".join(f"* `point` {number}\u202e" for number in range(9))
    assert parse_notes(body) == {"en": [f"point {number}" for number in range(MAX_NOTES)]}
    assert parse_notes("## English\n- " + "x" * 1000)["en"][0].endswith("…")
    assert parse_notes("**Full Changelog**: https://example.org\n- point") == {}


def test_versions_compare_by_number() -> None:
    assert parse_version("4.10.0") > parse_version("4.9.9")  # type: ignore[operator]
    assert parse_version("4.2") is None and parse_version("٤.2.0") is None


def test_only_an_installed_copy_can_update_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not updates.is_installed()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "DLX Tray.exe"))
    assert not updates.is_installed()
    (tmp_path / "unins000.exe").touch()
    assert updates.is_installed()
