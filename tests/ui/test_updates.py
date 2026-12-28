"""The update offer, its dialog and its settings against a loopback server."""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QSystemTrayIcon
from pytestqt.logging import _QtMessageCapture
from pytestqt.qtbot import QtBot
from tests.fakes.fake_github import FakeGitHub
from tests.ui.conftest import RunShell
from tests.ui.qml_view import click, edit_settings, item, open_page, write

from dlx_tray.config import Settings
from dlx_tray.services.updates import Problem, UpdateError, Updates
from dlx_tray.ui import shell as shell_module
from dlx_tray.ui import update_controller
from dlx_tray.ui.settings_controller import Credentials, SettingsController
from dlx_tray.ui.shell import Shell

type Connect = Callable[..., Updates]


@pytest.fixture(autouse=True)
def temporary_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def connect(
    shell: Shell, tmp_path: Path, fake_github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> Connect:
    """Connect the window to the server as an installed app."""
    monkeypatch.setattr(update_controller, "FIRST_TICK_MS", 0)
    shell.updates._installed = True

    def connect(*, automatic: bool = True, language: str = "en", address: str = "") -> Updates:
        updates = Updates(
            tmp_path / "updates.json", address=address or fake_github.url, current="4.2.0"
        )
        monkeypatch.setattr(updates, "start_setup", Mock())
        shell.updates.set_source(updates, language=language, automatic=automatic)
        return updates

    return connect


def _idle(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: shell.updates._worker is None)


def _offer(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(item(shell, "nav_update").isVisible)
    _idle(shell, qtbot)
    click(shell, "nav_update")
    qtbot.waitUntil(item(shell, "update_close").hasActiveFocus)


def _text(shell: Shell, name: str) -> str:
    found = item(shell, name)
    return found.property("text") if found.isVisible() else ""


def _points(shell: Shell) -> list[str]:
    def texts(parent: QQuickItem) -> Iterator[str]:
        for child in parent.childItems():
            if child.objectName() == "update_point":
                yield child.property("text")
            yield from texts(child)

    # A Repeater owns its items only visually.
    return list(texts(item(shell, "update_note").parentItem()))


def test_newer_version_shows_only_a_button(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub
) -> None:
    assert not item(shell, "nav_update").isVisible()
    connect()
    qtbot.waitUntil(item(shell, "nav_update").isVisible)
    assert _text(shell, "nav_update") == "9.8.7 available"
    assert not shell.dialog_open and not shell.updates.stage
    assert len(fake_github.requests) == 1
    # The next tick comes within the day.
    shell.updates._tick()
    _idle(shell, qtbot)
    assert len(fake_github.requests) == 1


def test_no_automatic_check_when_it_is_off(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub
) -> None:
    connect(automatic=False)
    qtbot.wait(100)
    assert not fake_github.requests
    open_page(shell, "about")
    click(shell, "check_updates_now")
    assert _text(shell, "update_status") == "Checking…"
    qtbot.waitUntil(lambda: _text(shell, "update_status") == "Version 9.8.7 is available")
    assert item(shell, "nav_update").isVisible()


def test_automatic_check_is_silent_without_a_connection(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    updates = connect(address="http://127.0.0.1:1")
    qtbot.waitUntil(lambda: shell.updates._timer.interval() == update_controller.TICK_MS)
    _idle(shell, qtbot)
    assert updates.is_due and not shell.updates.status and not shell.dialog_open
    open_page(shell, "about")
    click(shell, "check_updates_now")
    qtbot.waitUntil(lambda: _text(shell, "update_status").startswith("Could not reach GitHub"))


def test_about_tells_the_result(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub
) -> None:
    fake_github.release["tag_name"] = "v4.2.0"
    connect()
    open_page(shell, "about")
    qtbot.waitUntil(lambda: _text(shell, "update_status").startswith("You have the latest version"))
    assert "today" in _text(shell, "update_status")
    fake_github.status = 429
    click(shell, "check_updates_now")
    qtbot.waitUntil(lambda: _text(shell, "update_status").startswith("GitHub limits"))
    fake_github.status = 500
    click(shell, "check_updates_now")
    qtbot.waitUntil(lambda: "unexpected" in _text(shell, "update_status"))


@pytest.mark.parametrize("size", [(1100, 700), (640, 480)])
def test_offer_explains_and_starts_nothing(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub, size: tuple[int, int]
) -> None:
    shell.window.resize(*size)
    write(shell, "draft")
    connect()
    _offer(shell, qtbot)
    assert _points(shell) == ["First new thing on two lines.", "Second thing."]
    assert "no digital signature" in item(shell, "update_note").property("text")
    assert "Text page" in item(shell, "update_warning").property("text")
    # Enter means "Later", and Escape does the same.
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert not shell.updates.stage and item(shell, "nav_update").isVisible()
    _offer(shell, qtbot)
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert not shell.updates.stage
    assert len(fake_github.requests) == 1


def test_notes_follow_the_language(shell: Shell, qtbot: QtBot, connect: Connect) -> None:
    connect(language="uk")
    _offer(shell, qtbot)
    assert _points(shell) == ["Перша новина."]
    assert not _text(shell, "update_warning")


def test_update_downloads_starts_setup_and_closes(
    shell: Shell,
    qtbot: QtBot,
    connect: Connect,
    fake_github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The window would only hide in the tray if this were a usual close.
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    shell.tray._icon = Mock()
    updates = connect()
    _offer(shell, qtbot)
    fake_github.gate.clear()
    click(shell, "update_start")
    qtbot.waitUntil(lambda: _text(shell, "update_progress_text").startswith("Downloaded"))
    assert not shell.close_requested() and shell.updates.stage == "download"
    updates.start_setup.assert_not_called()  # type: ignore[attr-defined]
    fake_github.gate.set()
    qtbot.waitUntil(lambda: shell.is_closed)
    path, release, language, _cancel = updates.start_setup.call_args.args  # type: ignore[attr-defined]
    assert path.read_bytes() == fake_github.installer
    assert release.version == "9.8.7" and language == "en"
    # The release was read again before the download.
    assert [path.rsplit("/", 1)[-1] for path in fake_github.paths] == [
        "latest",
        "latest",
        release.installer,
    ]


def test_cancel_keeps_the_app_and_allows_another_try(
    shell: Shell,
    qtbot: QtBot,
    connect: Connect,
    fake_github: FakeGitHub,
    temporary_folder: Path,
) -> None:
    updates = connect()
    _offer(shell, qtbot)
    fake_github.gate.clear()
    click(shell, "update_start")
    qtbot.waitUntil(lambda: _text(shell, "update_progress_text").startswith("Downloaded"))
    click(shell, "update_close")
    assert not shell.updates.stage
    # A check on the About page waits for the end of the download.
    shell.updates.check()
    qtbot.waitUntil(lambda: shell.updates.status_kind == "available")
    assert not list(temporary_folder.iterdir()) and not shell.is_closed
    updates.start_setup.assert_not_called()  # type: ignore[attr-defined]
    fake_github.gate.set()
    _idle(shell, qtbot)
    click(shell, "nav_update")
    click(shell, "update_start")
    qtbot.waitUntil(lambda: shell.is_closed)


def test_newer_release_during_the_offer_asks_again(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub
) -> None:
    connect()
    _offer(shell, qtbot)
    fake_github.release["tag_name"] = "v9.9.0"
    fake_github.asset["name"] = "DLX-Tray-Setup-9.9.0.exe"
    click(shell, "update_start")
    qtbot.waitUntil(lambda: "9.9.0" in str(shell.updates.dialog.get("title")))
    assert shell.updates.stage == "offer"
    assert not any("download" in path for path in fake_github.paths)


def test_withdrawn_release_closes_the_dialog(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub
) -> None:
    connect()
    _offer(shell, qtbot)
    fake_github.release["tag_name"] = "v4.2.0"
    click(shell, "update_start")
    qtbot.waitUntil(lambda: not shell.updates.stage)
    assert not item(shell, "nav_update").isVisible()


@pytest.mark.parametrize(
    ("problem", "message", "retry"),
    [
        (Problem.OFFLINE, "keeps working", True),
        (Problem.RATE_LIMITED, "in an hour", False),
        (Problem.UNEXPECTED, "unexpected answer", True),
        (Problem.NOT_INSTALLABLE, "no checksum", False),
        (Problem.MISMATCH, "was removed", True),
        (Problem.DISK, "MB of free space", True),
        (Problem.BLOCKED, "antivirus", True),
    ],
)
def test_every_problem_leaves_the_app_open(
    shell: Shell,
    qtbot: QtBot,
    connect: Connect,
    monkeypatch: pytest.MonkeyPatch,
    problem: Problem,
    message: str,
    retry: bool,
) -> None:
    updates = connect()
    _offer(shell, qtbot)
    monkeypatch.setattr(updates, "start_setup", Mock(side_effect=UpdateError(problem)))
    click(shell, "update_start")
    qtbot.waitUntil(lambda: shell.updates.stage == "error")
    qtbot.waitUntil(item(shell, "update_close").hasActiveFocus)
    assert message in _text(shell, "update_message")
    assert item(shell, "update_retry").isVisible() is retry
    click(shell, "update_close")
    assert not shell.updates.stage and not shell.is_closed
    assert not shell._waits_for_answer and item(shell, "nav_update").isVisible()


def test_unsaved_work_is_asked_about_before_the_download(
    shell: Shell, qtbot: QtBot, connect: Connect, fake_github: FakeGitHub
) -> None:
    shell.set_settings_source(
        lambda parent: SettingsController(
            Settings(), Credentials(), save=Mock(), check_key=Mock(), parent=parent
        )
    )
    updates = connect()
    updates.start_setup.side_effect = UpdateError(Problem.BLOCKED)  # type: ignore[attr-defined]
    open_page(shell, "settings")
    shell.settings.edit("check_updates", False)
    shell.files.unsaved = True

    _offer(shell, qtbot)
    click(shell, "update_start")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    assert "file translation" in _text(shell, "question_text")
    click(shell, "question_cancel")
    assert not shell.updates.stage and shell.files.unsaved and shell.settings.dirty

    for refused in (True, False):
        _offer(shell, qtbot)
        click(shell, "update_start")
        qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
        click(shell, "question_accept")
        qtbot.waitUntil(lambda: "settings" in _text(shell, "question_text"))
        assert len(fake_github.requests) == 1
        click(shell, "question_cancel" if refused else "question_accept")
    qtbot.waitUntil(lambda: shell.updates.stage == "error")
    # The update failed, so the translation is still here and an exit asks again.
    click(shell, "update_close")
    assert shell.files.unsaved
    shell.exit_application()
    assert shell.question and not shell.is_closed
    shell.answer_question(False, False)
    shell.files.unsaved = False


def test_update_waits_for_a_running_task(
    shell: Shell, qtbot: QtBot, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect()
    qtbot.waitUntil(item(shell, "nav_update").isVisible)
    monkeypatch.setattr(shell.operations, "_thread", Mock())
    shell.operations.busy_changed.emit(True)
    _offer(shell, qtbot)
    assert not item(shell, "update_start").isEnabled()
    assert item(shell, "update_wait").isVisible()
    monkeypatch.setattr(shell.operations, "_thread", None)
    shell.operations.busy_changed.emit(False)
    assert item(shell, "update_start").isEnabled()
    # A check of a key runs apart from the other tasks.
    monkeypatch.setattr(shell.settings.controller, "_operation", Mock())
    shell.settings.changed.emit()
    assert not item(shell, "update_start").isEnabled()
    monkeypatch.setattr(shell.settings.controller, "_operation", None)
    shell.settings.changed.emit()


def test_a_copy_without_setup_only_links_to_the_release(
    shell: Shell, qtbot: QtBot, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = Mock()
    monkeypatch.setattr(QDesktopServices, "openUrl", opened)
    connect()
    shell.updates._installed = False
    _offer(shell, qtbot)
    assert not item(shell, "update_start").isVisible()
    assert "not installed with Setup" in _text(shell, "update_message")
    qtbot.wait(50)
    click(shell, "update_link")
    url = opened.call_args.args[0].toString()
    assert url == "https://github.com/zrumyk/DLX-Tray/releases/tag/v9.8.7"
    shell.updates.request()
    assert shell.updates.stage == "offer"


def _loader(shell: Shell) -> QObject:
    loader = shell.window.findChild(QObject, "update_dialog")
    assert loader is not None
    return loader


def test_a_dialog_that_cannot_load_does_not_block_the_app(
    request: pytest.FixtureRequest,
    qtbot: QtBot,
    qtlog: _QtMessageCapture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    folder = tmp_path / "qml"
    shutil.copytree(shell_module._MAIN.parent, folder)
    monkeypatch.setattr(shell_module, "_MAIN", folder / "Main.qml")
    monkeypatch.setattr(update_controller, "DIALOG_MS", 50)
    shell: Shell = request.getfixturevalue("shell")
    connect: Connect = request.getfixturevalue("connect")
    connect()
    qtbot.waitUntil(item(shell, "nav_update").isVisible)
    _idle(shell, qtbot)
    open_page(shell, "about")
    dialog = folder / "UpdateDialog.qml"
    source = dialog.read_text(encoding="utf-8")
    dialog.write_text("import QtQuick\nItem { broken", encoding="utf-8")
    with qtlog.disabled():
        click(shell, "about_update")
    assert shell.updates.stage == "offer" and not shell.updates.can_check
    qtbot.waitUntil(lambda: not shell.updates.stage)
    assert not shell.dialog_open and item(shell, "check_updates_now").isEnabled()
    assert "Could not show the update window" in shell.status.message
    assert "(stage offer, dialog failed, window shown, QML UpdateDialog.qml:2)" in caplog.text
    # The same file is loaded again, in the look of the window.
    dialog.write_text(source, encoding="utf-8")
    _offer(shell, qtbot)
    qtbot.wait(150)
    assert shell.updates.stage == "offer"
    theme = shell.window.property("theme")
    assert item(shell, "update_details").property("color") == theme.property("muted")


@pytest.mark.parametrize("stage", ["offer", "download"])
def test_a_dialog_that_gets_out_of_sight_ends_its_stage(
    shell: Shell,
    qtbot: QtBot,
    connect: Connect,
    fake_github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stage: str,
) -> None:
    monkeypatch.setattr(update_controller, "DIALOG_MS", 50)
    updates = connect()
    _offer(shell, qtbot)
    if stage == "download":
        fake_github.gate.clear()
        click(shell, "update_start")
        qtbot.waitUntil(lambda: shell.updates.progress > 0)
    assert shell.updates.stage == stage
    _loader(shell).property("item").setProperty("visible", False)
    qtbot.waitUntil(lambda: not shell.updates.stage)
    fake_github.gate.set()
    _idle(shell, qtbot)
    assert not shell.dialog_open and f"stage {stage}, dialog closed" in caplog.text
    assert isinstance(updates.start_setup, Mock)
    updates.start_setup.assert_not_called()
    _offer(shell, qtbot)


def test_a_dialog_that_nobody_asked_for_is_named(
    shell: Shell, caplog: pytest.LogCaptureFixture
) -> None:
    shell.updates.dialog_missing.emit()
    assert "dialog never asked for" in caplog.text


def test_a_hidden_window_keeps_the_offer(
    shell: Shell, qtbot: QtBot, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update_controller, "DIALOG_MS", 50)
    connect()
    _offer(shell, qtbot)
    for change in (shell.window.hide, shell.window.showMinimized, shell.window.showNormal):
        change()
        qtbot.wait(150)
        assert shell.updates.stage == "offer"


def test_the_start_of_setup_goes_on_without_the_dialog(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update_controller, "DIALOG_MS", 50)
    missing = Mock()
    shell.updates.dialog_missing.connect(missing)
    shell.updates._set_stage("starting")
    shell.updates.set_dialog_shown(False)
    qtbot.wait(150)
    assert shell.updates.stage == "starting"
    missing.assert_not_called()
    shell.updates._set_stage("")


@pytest.mark.usefixtures("dlx_process")
def test_app_saves_the_switch(
    run_shell: RunShell, tmp_path: Path, fake_github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update_controller, "FIRST_TICK_MS", 3_600_000)

    def check(shell: Shell) -> None:
        assert shell.updates._automatic
        edit_settings(shell, lambda page: page.edit("check_updates", False))
        assert not shell.updates._automatic

    run_shell(
        Settings.model_validate({"update_url": fake_github.url, "dlx_mode": "official_only"}), check
    )
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved["check_updates"] is False and "update_url" not in saved
    assert not fake_github.requests
