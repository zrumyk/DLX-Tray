"""The backup in the settings: make one, restore one and go back (ADR-087)."""

import errno
import json
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QMetaObject, QObject, Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.services.test_backup import entry, fill
from tests.ui.conftest import RunShell
from tests.ui.qml_view import choose_file, click, item, open_page

from dlx_tray import app
from dlx_tray.config import Settings
from dlx_tray.services import autostart, backup, restore
from dlx_tray.services.restore import MixedDataError
from dlx_tray.ui import backup_controller
from dlx_tray.ui.shell import Shell


@pytest.fixture
def other(tmp_path: Path) -> Path:
    """A backup of another computer."""
    folder = tmp_path / "other"
    fill(
        folder,
        history=tuple(entry(f"h{number}", number) for number in range(4)),
        saved=(entry("vier", 4),),
        glossaries={"Bahn": "потяг"},
        settings={"theme": "dark"},
    )
    path = tmp_path / "other.dlxbackup"
    backup.create(folder, path, version="4.7.0", with_history=True)
    return path


@pytest.fixture
def page(shell: Shell, tmp_path: Path) -> Shell:
    """The settings of a profile with some data."""
    fill(
        tmp_path,
        history=(entry("eins", 1), entry("zwei", 20)),
        saved=(entry("drei", 3),),
        glossaries={"Reise": "вокзал"},
    )
    open_page(shell, "settings")
    return shell


def wait(shell: Shell, qtbot: QtBot, stage: str = "") -> None:
    qtbot.waitUntil(lambda: shell.backups.stage == stage)
    qtbot.wait(30)


def ask(shell: Shell) -> None:
    # The page scrolls to what has the focus.
    item(shell, "make_backup").forceActiveFocus()
    click(shell, "make_backup")


def text(shell: Shell, name: str) -> str:
    return str(item(shell, name).property("text"))


def save_as(shell: Shell, path: Path) -> None:
    """Choose a path in the dialog that a button has opened."""
    dialog = shell.window.findChild(QObject, "backup_save_dialog")
    assert dialog is not None and dialog.property("visible")
    # The dialog that Qt draws here has another choice of its own.
    dialog.blockSignals(True)
    QMetaObject.invokeMethod(dialog, "close")
    dialog.blockSignals(False)
    shell.set_file_dialog_open(False)
    choose_file(shell, "backup_save_dialog", path)


def check(shell: Shell, qtbot: QtBot, path: Path, stage: str = "restore") -> None:
    # Qt warns about a file that is gone.
    shell.backups.check(QUrl.fromLocalFile(str(path)))
    wait(shell, qtbot, stage)


def test_a_backup_is_made_without_the_history_first(
    page: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    ask(page)
    wait(page, qtbot, "make")
    assert not item(page, "backup_history").property("checked")
    assert "2" in text(page, "backup_history") and "not encrypted" in text(page, "backup_warning")
    assert item(page, "backup_save").hasActiveFocus()
    click(page, "backup_save")
    # The ending is not forgotten if the user types another name.
    save_as(page, tmp_path / "mine")
    qtbot.waitUntil(lambda: bool(page.backups.note))
    assert "without the history" in text(page, "backup_note") and not page.dialog_open
    copy = backup.read(tmp_path / "mine.dlxbackup")
    assert copy.counts == backup.Counts(1, 1, None) and copy.version == page.version


def test_the_history_goes_along_if_it_is_ticked(
    page: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(page)
    wait(page, qtbot, "make")
    click(page, "backup_history")
    click(page, "backup_save")
    save_as(page, tmp_path / "missing" / "a.dlxbackup")
    qtbot.waitUntil(lambda: page.backups.note_warns)
    assert "folder cannot be written to" in text(page, "backup_note")
    qtbot.wait(30)
    # Another folder keeps the answer about the history.
    click(page, "backup_note_action")
    path = tmp_path / "a.dlxbackup"
    save_as(page, path)
    qtbot.waitUntil(lambda: page.backups.note_action == "show")
    assert backup.read(path).counts.history == 2
    shown: list[Path] = []
    monkeypatch.setattr(backup_controller, "select_in_explorer", shown.append)
    click(page, "backup_note_action")
    assert shown == [path]
    path.unlink()
    click(page, "backup_note_action")
    assert page.backups.note_warns and shown == [path]


def test_a_dialog_can_be_left_with_the_keyboard(page: Shell, qtbot: QtBot, other: Path) -> None:
    ask(page)
    wait(page, qtbot, "make")
    QTest.keyClick(page.window, Qt.Key.Key_Escape)
    assert not page.dialog_open
    check(page, qtbot, other)
    # Nothing is replaced by a quick Enter.
    assert item(page, "backup_close").hasActiveFocus()
    QTest.keyClick(page.window, Qt.Key.Key_Space)
    assert not page.dialog_open and not page.backups.restarts


def test_a_backup_is_shown_before_anything_happens(
    page: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    page.backups.history_limit = 5
    choose_file(page, "backup_open_dialog", other)
    wait(page, qtbot, "restore")
    copy = page.backups.copy
    assert copy["made"].startswith("Made on ") and "4.7.0" in copy["made"]
    assert (copy["glossaries"], copy["saved"], copy["history"]) == ("1", "1", "4")
    assert "6 entries" in copy["merge"] and "the 1 oldest" in copy["merge"]
    assert text(page, "backup_restore") == "Merge and restart"
    # The arrows change the way.
    item(page, "backup_merge").forceActiveFocus()
    QTest.keyClick(page.window, Qt.Key.Key_Down)
    assert text(page, "backup_restore") == "Replace and restart"
    assert item(page, "backup_restore").property("dangerous")
    QTest.keyClick(page.window, Qt.Key.Key_Up)
    assert item(page, "backup_merge").property("checked")
    assert not (tmp_path / "restore").exists()


def test_a_restore_is_prepared_and_the_app_ends(
    page: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    check(page, qtbot, other)
    click(page, "backup_replace")
    click(page, "backup_restore")
    qtbot.waitUntil(lambda: page.is_closed)
    assert page.backups.restarts
    marker = json.loads((tmp_path / "restore" / "next" / "marker.json").read_text())
    assert marker["state"] == "waiting" and marker["mode"] == "replace"


def test_unsaved_work_is_asked_about_first(page: Shell, qtbot: QtBot, other: Path) -> None:
    page.settings.edit("retries", "7")
    check(page, qtbot, other)
    click(page, "backup_restore")
    assert page.question["title"] == "Discard changes?"
    click(page, "question_cancel")
    qtbot.wait(50)
    assert not page.is_closed and not page.backups.restarts and page.settings.dirty
    page.files.unsaved = True
    check(page, qtbot, other)
    click(page, "backup_restore")
    assert "translation" in page.question["text"]
    click(page, "question_accept")
    assert page.question["title"] == "Discard changes?"
    click(page, "question_accept")
    # Neither question comes a second time.
    qtbot.waitUntil(lambda: page.is_closed)
    assert page.backups.restarts


def test_a_running_task_is_not_interrupted(
    page: Shell, qtbot: QtBot, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    check(page, qtbot, other)
    monkeypatch.setattr(type(page.operations), "is_busy", property(lambda _self: True))
    page.backups.request_restore("merge")
    qtbot.wait(30)
    assert not page.backups.restarts and "Wait until" in page.status.text


def test_an_app_that_stays_open_takes_the_restore_back(
    page: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    page.backups.restart_requested.disconnect(page.exit_application)
    check(page, qtbot, other)
    click(page, "backup_restore")
    qtbot.waitUntil(lambda: page.backups.restarts)
    page._abandon_exit()
    assert not page.backups.restarts and not (tmp_path / "restore" / "next").exists()


@pytest.mark.parametrize(
    ("make", "title"),
    [
        (lambda path: path.write_bytes(b"other"), "This file cannot be restored"),
        (lambda path: path.unlink(), "Could not restore the data"),
    ],
)
def test_a_wrong_file_is_explained(
    page: Shell, qtbot: QtBot, other: Path, make: Callable[[Path], object], title: str
) -> None:
    make(other)
    check(page, qtbot, other, "problem")
    assert page.backups.problem["title"] == title
    assert text(page, "backup_text").endswith("Nothing was changed.")
    # An exit has to wait for the open dialog.
    page.exit_application()
    assert not page.is_closed
    click(page, "backup_close")
    assert not page.dialog_open


@pytest.mark.parametrize(
    ("error", "words"),
    [
        (backup.NewerBackupError(), "newer version"),
        (OSError(errno.ENOSPC, "full"), "disk is full"),
    ],
)
def test_other_reasons_have_their_own_words(
    page: Shell,
    qtbot: QtBot,
    other: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    words: str,
) -> None:
    monkeypatch.setattr(backup, "read", Mock(side_effect=error))
    check(page, qtbot, other, "problem")
    assert words in " ".join(page.backups.problem.values())


def test_a_long_check_can_be_cancelled(
    page: Shell, qtbot: QtBot, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(_path: Path, progress: backup.Progress) -> Any:
        while True:
            progress(0.4)
            QTest.qSleep(5)

    monkeypatch.setattr(backup, "read", read)
    check(page, qtbot, other, "work")
    qtbot.waitUntil(lambda: item(page, "backup_progress").property("value") == 0.4)
    click(page, "backup_close")
    wait(page, qtbot)
    assert not page.dialog_open


# After the restart


def restored(folder: Path, other: Path, *, mode: Any = "merge") -> None:
    fill(
        folder,
        history=(entry("eins", 1),),
        saved=(entry("vier", 4),),
        glossaries={"Reise": "вокзал"},
        settings={},
    )
    restore.stage(folder, other, mode, history_limit=500)
    restore.carry_out(folder)


def test_the_result_is_shown_after_the_restart(
    shell: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    restored(tmp_path, other)
    shell.backups.load(lacks_key=True)
    qtbot.waitUntil(lambda: item(shell, "backup_result").isVisible())
    note = text(shell, "backup_result")
    assert "glossaries 1, saved translations 0, history 4" in note
    assert "Already here before: 1." in note and "DeepL key" in note
    qtbot.waitUntil(lambda: item(shell, "settings_view").property("contentY") > 0)
    # The next start shows it too, but no longer opens the page.
    opened: list[str] = []
    shell.page_requested.connect(opened.append)
    shell.backups.load(lacks_key=False)
    assert not opened and shell.backups.can_go_back
    assert "DeepL key" not in shell.backups.result


def test_going_back_asks_and_names_later_changes(
    shell: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    restored(tmp_path, other)
    shell.backups.load(lacks_key=False)
    qtbot.waitUntil(lambda: item(shell, "backup_result").isVisible())
    click(shell, "backup_go_back")
    qtbot.waitUntil(lambda: bool(shell.question))
    assert shell.question["text"] == "New history stays. The app starts again."
    click(shell, "question_cancel")
    assert not shell.backups.restarts
    store = backup.SavedStore(tmp_path / backup.HISTORY)
    store.add(entry("neu", 9))
    click(shell, "backup_go_back")
    qtbot.waitUntil(lambda: bool(shell.question))
    assert "will be gone: 1." in shell.question["text"]
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: shell.is_closed)
    assert shell.backups.restarts
    restore.carry_out(tmp_path)
    assert [item.name for item in backup.GlossaryStore(tmp_path / backup.GLOSSARIES).list()] == [
        "Reise"
    ]


def test_a_cleared_history_takes_the_copies_along(
    shell: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    restored(tmp_path, other)
    shell.set_history(tmp_path / backup.HISTORY, enabled=True, limit=500)
    shell.backups.load(lacks_key=False)
    open_page(shell, "history")
    qtbot.waitUntil(lambda: shell.history.can_clear)
    shell._ask_to_clear_history()
    assert "before the last restore" in shell.question["text"]
    shell.answer_question(True, False)
    assert not restore.has_copies(tmp_path) and not shell.backups.result
    qtbot.waitUntil(lambda: not shell.history._history.is_loading)
    shell._ask_to_clear_history()
    assert "before the last restore" not in shell.question["text"]
    shell.answer_question(False, False)


@pytest.mark.parametrize("reason", ["space", "stopped", "other"])
def test_a_failed_restore_is_explained_once(
    shell: Shell, qtbot: QtBot, tmp_path: Path, reason: str
) -> None:
    (tmp_path / "restore").mkdir()
    (tmp_path / "restore" / "failed.json").write_text(json.dumps({"reason": reason}))
    shell.backups.load(lacks_key=False)
    wait(shell, qtbot, "problem")
    assert text(shell, "backup_text").endswith("All your data is as it was.")
    click(shell, "backup_close")
    shell.backups.load(lacks_key=False)
    assert not shell.dialog_open


# The app itself


@pytest.mark.usefixtures("dlx_process")
def test_the_app_starts_again_only_for_a_restore(
    run_shell: RunShell, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results: list[int] = []
    run = app._run_window

    def record(*args: Any, **options: Any) -> int:
        results.append(run(*args, **options))
        return 0

    monkeypatch.setattr(app, "_run_window", record)
    run_shell(Settings(), lambda _shell: None)
    run_shell(Settings(), lambda shell: setattr(shell.backups, "restarts", True))
    assert results == [0, app._RESTART]


def primary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: int) -> list[str]:
    done: list[str] = []
    monkeypatch.setattr(app.config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "QApplication", Mock())
    monkeypatch.setattr(app, "QIcon", Mock())
    monkeypatch.setattr(app, "_run_window", lambda *_args, **_options: result)
    monkeypatch.setattr(
        app,
        "interface_language",
        Mock(return_value=Mock(__enter__=Mock(), __exit__=Mock(return_value=None))),
    )

    def start() -> None:
        # The new process needs the profile for itself.
        with app.single_instance(tmp_path) as server:
            done.append("free" if server is not None else "taken")

    monkeypatch.setattr(autostart, "start_again", start)
    return done


def test_the_profile_is_free_before_the_new_start(
    qapp: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    done = primary(monkeypatch, tmp_path, app._RESTART)
    assert app.run(["dlx-tray"]) == 0 and done == ["free"]
    done = primary(monkeypatch, tmp_path, 3)
    assert app.run(["dlx-tray"]) == 3 and not done


def test_a_waiting_restore_comes_before_the_settings(
    qapp: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, other: Path
) -> None:
    fill(tmp_path, settings={"theme": "light"})
    restore.stage(tmp_path, other, "replace", history_limit=500)
    primary(monkeypatch, tmp_path, 0)
    seen: list[str] = []
    monkeypatch.setattr(
        app, "_run_window", lambda _app, settings, *_a, **_o: seen.append(settings.theme) or 0
    )
    assert app.run(["dlx-tray"]) == 0 and seen == ["dark"]


def test_mixed_data_is_not_opened(
    qapp: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    primary(monkeypatch, tmp_path, 0)
    said: list[str] = []
    monkeypatch.setattr(app, "carry_out", Mock(side_effect=MixedDataError))
    monkeypatch.setattr(app, "show_error", said.append)
    monkeypatch.setattr(app, "_run_window", Mock(side_effect=AssertionError))
    assert app.run(["dlx-tray"]) == 1 and "Restart the computer" in said[0]


def test_the_packaged_app_starts_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    popen = Mock()
    monkeypatch.setattr(autostart.subprocess, "Popen", popen)
    autostart.start_again()
    assert popen.call_args.args[0][1:] == ["-m", "dlx_tray"]
    monkeypatch.setattr(autostart.sys, "frozen", True, raising=False)
    autostart.start_again()
    assert popen.call_args.args[0] == [autostart.sys.executable]
    assert popen.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


@pytest.mark.parametrize("ends", [False, True])
def test_a_late_cancel_still_stops_the_restore(
    page: Shell,
    qtbot: QtBot,
    tmp_path: Path,
    other: Path,
    monkeypatch: pytest.MonkeyPatch,
    ends: bool,
) -> None:
    check(page, qtbot, other)
    stage, gate = restore.stage, Event()

    def slow(*args: Any, **options: Any) -> None:
        stage(*args, **options)
        # The marker stands, and the thread has not ended yet.
        assert gate.wait(10)

    monkeypatch.setattr(restore, "stage", slow)
    page.files.unsaved = True
    click(page, "backup_restore")
    click(page, "question_accept")
    marker = tmp_path / "restore" / "next" / "marker.json"
    qtbot.waitUntil(marker.exists)
    if ends:
        # The app quits in the meantime.
        gate.set()
        page.backups.wait()
        assert not marker.exists() and not page.backups.restarts
        page.files.unsaved = False
        return
    click(page, "backup_close")
    gate.set()
    wait(page, qtbot)
    assert not marker.exists() and not page.backups.restarts and not page.is_closed
    # The consent to lose the file was only for the restore.
    page.exit_application()
    assert "not been saved" in page.question["text"]
    click(page, "question_cancel")
    page.files.unsaved = False


def test_a_refused_question_takes_the_restore_back(
    page: Shell, qtbot: QtBot, tmp_path: Path, other: Path
) -> None:
    page.backups.restart_requested.disconnect(page.exit_application)
    check(page, qtbot, other)
    click(page, "backup_restore")
    qtbot.waitUntil(lambda: page.backups.restarts)
    # Edited while the exit was waiting for DLX.
    page.settings.edit("retries", "7")
    page.exit_application()
    click(page, "question_cancel")
    assert not page.backups.restarts and not (tmp_path / "restore" / "next").exists()


def test_the_way_back_stays_beside_other_messages(
    shell: Shell, qtbot: QtBot, tmp_path: Path, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored(tmp_path, other)
    shell.backups.load(lacks_key=False)
    shell.backups.make(QUrl.fromLocalFile(str(tmp_path / "b.dlxbackup")), False)
    qtbot.waitUntil(lambda: item(shell, "backup_note").isVisible())
    assert item(shell, "backup_go_back").isVisible() and shell.backups.note_action == "show"
    # Another folder would not help here.
    monkeypatch.setattr(restore, "count_changes", Mock(side_effect=OSError))
    shell.backups.ask_to_undo()
    qtbot.waitUntil(lambda: shell.backups.note_warns)
    assert shell.backups.note_action == "" and shell.backups.can_go_back


def test_a_failed_restore_opens_the_window_of_a_start_in_the_tray(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vault: Mock
) -> None:
    monkeypatch.setattr(app.config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    (tmp_path / "restore").mkdir()
    (tmp_path / "restore" / "failed.json").write_text('{"reason": "stopped"}')
    seen: list[bool] = []
    shells: list[Shell] = []

    class Started(Shell):
        def __init__(self, *args: Any, **options: Any) -> None:
            super().__init__(*args, **options)
            shells.append(self)

    monkeypatch.setattr(app, "Shell", Started)

    def look() -> None:
        shell = shells[0]
        seen.append(shell.window.isVisible())
        shell.backups.cancel()
        shell.exit_application()

    QTimer.singleShot(0, look)
    # Left alone, it would end the loops of a later test.
    timeout = QTimer(singleShot=True, interval=20_000)
    timeout.timeout.connect(qapp.quit)
    timeout.start()
    settings = Settings(dlx_mode="official_only", selection_hotkey="")
    with app.ExitStack() as stack:
        app._run_window(qapp, settings, stack, start_in_tray=True)
    timeout.stop()
    assert seen == [True]


def test_a_failed_new_start_is_explained(
    qapp: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    primary(monkeypatch, tmp_path, app._RESTART)
    said: list[str] = []
    monkeypatch.setattr(autostart, "start_again", Mock(side_effect=OSError))
    monkeypatch.setattr(app, "show_error", said.append)
    assert app.run(["dlx-tray"]) == 1 and "Open it yourself" in said[0]


def test_a_copy_that_stays_for_now_is_named(shell: Shell, tmp_path: Path, other: Path) -> None:
    restored(tmp_path, other)
    shell.backups.load(lacks_key=False)
    with (tmp_path / "restore" / "last" / "old" / backup.HISTORY).open("rb"):
        shell.backups.forget_copies()
    assert "at the next start" in shell.backups.note and not shell.backups.can_go_back
