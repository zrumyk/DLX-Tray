"""A translated file that nobody has saved, when the app has to end or has ended (ADR-085)."""

from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QMetaObject, QObject, QUrl
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import choose_file, click, item, open_page

from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.recovery import RecoveryStore, new_key
from dlx_tray.ui.shell import Shell


@pytest.fixture
def store(tmp_path: Path) -> RecoveryStore:
    """The folder that the shell uses."""
    return RecoveryStore(tmp_path / "unsaved")


@pytest.fixture
def translated(
    shell: Shell, qtbot: QtBot, tmp_path: Path, fake_dlx: FakeDLXFactory, store: RecoveryStore
) -> Iterator[Shell]:
    """A shell with a translated file, whose copy is written."""
    path = tmp_path / "letter.txt"
    path.write_text("One", encoding="utf-8")
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        shell.set_dlx_connection("DLX", TranslationJob(translator=translator, request_delay=0))
        open_page(shell, "files")
        choose_file(shell, "open_dialog", path)
        qtbot.waitUntil(lambda: shell.files.file is not None and not shell.is_busy)
        click(shell, "file_translate")
        qtbot.waitUntil(lambda: shell.files.unsaved and not shell.is_busy)
        qtbot.waitUntil(lambda: bool(store.list()))
        yield shell


def _end(shell: Shell, qtbot: QtBot) -> Mock:
    """Windows asks whether the session may end."""
    manager = Mock()
    shell.end_session(manager)
    return manager


def _finish_dialog(shell: Shell, path: Path | None) -> None:
    """Choose a path or cancel in the dialog that a button has opened."""
    found = shell.window.findChild(QObject, "save_dialog")
    assert found is not None and found.property("visible")
    if path is None:
        QMetaObject.invokeMethod(found, "reject")
    else:
        # The dialog that Qt draws here has another choice of its own.
        found.blockSignals(True)
        QMetaObject.invokeMethod(found, "close")
        found.blockSignals(False)
        shell.set_file_dialog_open(False)
        choose_file(shell, "save_dialog", path)


@pytest.mark.parametrize("hidden", [False, True])
def test_the_end_of_the_session_stops_and_asks(
    translated: Shell, qtbot: QtBot, store: RecoveryStore, hidden: bool
) -> None:
    shell = translated
    if hidden:
        shell.window.hide()
    manager = _end(shell, qtbot)
    # Windows gets its answer before anything else happens.
    manager.cancel.assert_called_once_with()
    assert not shell.question
    qtbot.waitUntil(lambda: bool(shell.question))
    assert shell.window.isVisible() and shell.question["title"] == "Windows is closing the apps"
    assert "letter.txt" in shell.question["text"]
    qtbot.waitUntil(item(shell, "question_save").hasActiveFocus)
    click(shell, "question_cancel")
    assert shell.files.unsaved and not shell.is_closed and store.list()
    # It asks every time.
    assert _end(shell, qtbot).cancel.called
    qtbot.waitUntil(lambda: bool(shell.question))
    click(shell, "question_accept")
    assert shell.is_closed
    shell.recovery.wait()
    assert not store.list()


def test_setup_is_named(translated: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    frame = Mock(ends_for_setup=True)
    monkeypatch.setattr(translated, "_frame", frame)
    _end(translated, qtbot)
    frame.block_end.assert_called_once_with("A translated file has not been saved.")
    qtbot.waitUntil(lambda: bool(translated.question))
    assert translated.question["title"] == "Setup wants to close DLX Tray"
    frame.allow_end.assert_not_called()
    click(translated, "question_cancel")
    frame.allow_end.assert_called_once_with()


def test_without_an_unsaved_file_nothing_is_stopped(shell: Shell, qtbot: QtBot) -> None:
    assert not _end(shell, qtbot).cancel.called
    qtbot.wait(20)
    assert not shell.question


def test_saving_from_the_question_ends_the_app(
    translated: Shell, qtbot: QtBot, store: RecoveryStore, tmp_path: Path
) -> None:
    shell = translated
    open_page(shell, "text")
    _end(shell, qtbot)
    qtbot.waitUntil(lambda: bool(shell.question))
    with qtbot.waitSignal(shell.save_requested):
        click(shell, "question_save")
    assert shell.window.property("page") == 1 and not shell.question
    _finish_dialog(shell, tmp_path / "Brief.txt")
    qtbot.waitUntil(lambda: shell.is_closed)
    assert (tmp_path / "Brief.txt").read_text(encoding="utf-8") == "[UK] One"
    shell.recovery.wait()
    assert not store.list()


def test_a_cancelled_dialog_leaves_the_app_open(
    translated: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = translated
    shell.exit_application()
    assert shell.question["title"] == "Save the translation before you exit?"
    click(shell, "question_save")
    _finish_dialog(shell, None)
    assert not shell.question and not shell.is_closed
    # A later save is an ordinary one.
    choose_file(shell, "save_dialog", tmp_path / "Brief.txt")
    qtbot.waitUntil(lambda: shell.files.progress == "saved" and not shell.is_busy)
    qtbot.wait(20)
    assert not shell.is_closed


def test_a_refused_replacement_leaves_the_app_open(
    translated: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = translated
    (tmp_path / "Brief.txt").write_text("old")
    shell.exit_application()
    click(shell, "question_save")
    _finish_dialog(shell, tmp_path / "Brief")
    qtbot.waitUntil(lambda: bool(shell.question))
    assert shell.question["title"] == "Replace file?"
    click(shell, "question_cancel")
    qtbot.wait(20)
    assert not shell.question and not shell.is_closed and shell.files.unsaved
    assert (tmp_path / "Brief.txt").read_text() == "old"


def test_a_failed_save_asks_again_and_keeps_the_copy(
    translated: Shell, qtbot: QtBot, store: RecoveryStore, tmp_path: Path
) -> None:
    shell = translated
    shell.exit_application()
    click(shell, "question_save")
    _finish_dialog(shell, tmp_path / "missing" / "Brief.txt")
    qtbot.waitUntil(lambda: bool(shell.question))
    assert shell.question["title"] == "Could not save the translation"
    assert not shell.is_closed and store.list()
    qtbot.waitUntil(lambda: not shell.is_busy)
    click(shell, "question_save")
    _finish_dialog(shell, None)
    qtbot.wait(20)
    # The old problem does not bring the question back.
    assert not shell.question and not shell.is_closed


def test_the_end_waits_for_a_running_operation(
    translated: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shell, go, save = translated, Event(), SourceFile.save

    def slow(*args: object, **options: object) -> None:
        assert go.wait(5)
        save(*args, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(SourceFile, "save", slow)
    choose_file(shell, "save_dialog", tmp_path / "Brief.txt")
    assert shell.is_busy
    assert _end(shell, qtbot).cancel.called
    qtbot.wait(20)
    assert not shell.question
    go.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    qtbot.wait(20)
    # The file is saved by now.
    assert not shell.question and not shell.files.unsaved and not shell.is_closed


def test_an_open_dialog_is_not_replaced(translated: Shell, qtbot: QtBot) -> None:
    shell = translated
    shell.set_file_dialog_open(True)
    assert _end(shell, qtbot).cancel.called
    qtbot.wait(20)
    assert not shell.question
    shell.set_file_dialog_open(False)


def test_a_saved_or_replaced_translation_leaves_no_copy(
    translated: Shell, qtbot: QtBot, store: RecoveryStore, tmp_path: Path
) -> None:
    shell = translated
    [first] = store.list()
    click(shell, "file_translate")
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: shell.files.unsaved and not shell.is_busy)
    qtbot.waitUntil(lambda: len(store.list()) == 1 and store.list()[0].key != first.key)
    choose_file(shell, "save_dialog", tmp_path / "Brief.txt")
    qtbot.waitUntil(lambda: shell.files.progress == "saved")
    qtbot.waitUntil(lambda: not store.list())


def test_a_missing_copy_is_named(
    shell: Shell, qtbot: QtBot, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A file in the place of the folder.
    (tmp_path / "unsaved").write_text("")
    path = tmp_path / "letter.txt"
    path.write_text("One", encoding="utf-8")
    shell.files.file = SourceFile.read(path)
    shell.files.unsaved = True
    shell.recovery.keep("letter-translated.txt", path, lambda target: target.write_text("Eins"))
    qtbot.waitUntil(lambda: shell.recovery.copy_failed)
    assert "letter" not in caplog.text
    shell.recovery.drop()
    assert not shell.recovery.copy_failed
    shell.files.unsaved = False


type Leave = Callable[..., None]


@pytest.fixture
def leave(store: RecoveryStore, tmp_path: Path) -> Leave:
    """What an app that ended has left."""

    def write(*names: str) -> None:
        for name in names:
            store.write(new_key(), name, tmp_path / "source.txt", lambda path: _write(path))

    return write


def _write(path: Path) -> None:
    path.write_text("Eins", encoding="utf-8")


def _load(shell: Shell, qtbot: QtBot) -> None:
    with qtbot.waitSignal(shell.recovery.found):
        shell.recovery.load()


def test_the_next_start_offers_the_file(
    shell: Shell, qtbot: QtBot, leave: Leave, store: RecoveryStore, tmp_path: Path
) -> None:
    leave("letter-translated.txt")
    _load(shell, qtbot)
    assert shell.window.property("page") == 1
    qtbot.waitUntil(item(shell, "recovered_save").isVisible)
    assert item(shell, "recovered_name").property("text") == "letter-translated.txt"
    # The original stays, and nothing is lost by a failed try.
    (tmp_path / "source.txt").write_text("One")
    choose_file(shell, "recovered_save_dialog", tmp_path / "source.txt")
    # The dialog of the app sets the key with its opening.
    assert store.list()
    shell.save_recovered(store.list()[0].key, QUrl.fromLocalFile(str(tmp_path / "source.txt")))
    qtbot.waitUntil(lambda: bool(shell.recovery.problem) and not shell.is_busy)
    assert (tmp_path / "source.txt").read_text() == "One" and store.list()
    shell.save_recovered(store.list()[0].key, QUrl.fromLocalFile(str(tmp_path / "Brief")))
    qtbot.waitUntil(lambda: not shell.recovery.files and not shell.is_busy)
    assert (tmp_path / "Brief.txt").read_text() == "Eins" and not store.list()
    qtbot.waitUntil(item(shell, "open_file").hasActiveFocus)


def test_another_format_is_refused(
    shell: Shell, qtbot: QtBot, leave: Leave, store: RecoveryStore, tmp_path: Path
) -> None:
    leave("letter-translated.txt")
    _load(shell, qtbot)
    shell.save_recovered(store.list()[0].key, QUrl.fromLocalFile(str(tmp_path / "Brief.docx")))
    assert ".txt" in shell.recovery.problem and store.list()


def test_several_files_are_saved_together(
    shell: Shell, qtbot: QtBot, leave: Leave, store: RecoveryStore, tmp_path: Path
) -> None:
    leave("one.txt", "two.txt")
    (tmp_path / "all").mkdir()
    (tmp_path / "all" / "one.txt").write_text("mine")
    _load(shell, qtbot)
    dialog = shell.window.findChild(QObject, "recovered_folder_dialog")
    assert dialog is not None
    dialog.setProperty("selectedFolder", QUrl.fromLocalFile(str(tmp_path / "all")))
    shell.save_all_recovered(QUrl.fromLocalFile(str(tmp_path / "all")))
    qtbot.waitUntil(lambda: not shell.recovery.files and not shell.is_busy)
    names = {path.name for path in (tmp_path / "all").iterdir()}
    assert names == {"one.txt", "one (2).txt", "two.txt"} and not store.list()
    assert (tmp_path / "all" / "one.txt").read_text() == "mine"


def test_a_failed_save_of_all_keeps_the_rest(
    shell: Shell,
    qtbot: QtBot,
    leave: Leave,
    store: RecoveryStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dlx_tray.ui import recovery_controller

    leave("one.txt", "two.txt")
    _load(shell, qtbot)
    save, calls = recovery_controller.save_beside_others, []

    def once(*args: object) -> object:
        calls.append(args)
        if len(calls) == 1:
            raise PermissionError
        return save(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(recovery_controller, "save_beside_others", once)
    shell.save_all_recovered(QUrl.fromLocalFile(str(tmp_path)))
    qtbot.waitUntil(lambda: bool(shell.recovery.problem) and not shell.is_busy)
    qtbot.waitUntil(lambda: len(shell.recovery.files) == 1)
    # The first one failed, and the second one was still saved.
    assert len(store.list()) == 1 and len(calls) == 2


def test_deleting_asks_first(
    shell: Shell, qtbot: QtBot, leave: Leave, store: RecoveryStore
) -> None:
    leave("one.txt", "two.txt")
    _load(shell, qtbot)
    qtbot.wait(20)
    click(shell, "recovered_delete")
    assert shell.question["title"] == "Delete all unsaved translations?"
    click(shell, "question_cancel")
    assert len(store.list()) == 2
    shell.ask_to_delete_recovered([shell.recovery.files[0]["key"]])
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: len(shell.recovery.files) == 1)
    assert len(store.list()) == 1 and item(shell, "recovered_name").property("text")


def test_another_file_can_be_opened_first(
    shell: Shell, qtbot: QtBot, leave: Leave, store: RecoveryStore, tmp_path: Path
) -> None:
    leave("one.txt")
    _load(shell, qtbot)
    path = tmp_path / "letter.txt"
    path.write_text("One", encoding="utf-8")
    choose_file(shell, "open_dialog", path)
    qtbot.waitUntil(lambda: shell.files.file is not None and not shell.is_busy)
    assert item(shell, "file_translate").isVisible()
    shell.close_file()
    qtbot.waitUntil(lambda: item(shell, "recovered_save").isVisible())
    assert store.list()


def test_a_start_without_unsaved_files_changes_nothing(shell: Shell, qtbot: QtBot) -> None:
    found = Mock()
    shell.recovery.found.connect(found)
    shell.recovery.load()
    qtbot.waitUntil(lambda: shell.recovery._reading is None)
    assert not found.called and shell.window.property("page") == 0


def test_an_abandoned_exit_asks_about_the_file_again(
    translated: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, store: RecoveryStore
) -> None:
    shell = translated
    monkeypatch.setattr(shell.automatic, "stop", lambda: False)
    shell.exit_application()
    click(shell, "question_accept")
    assert not shell.is_closed
    # A dialog opens while the exit waits for DLX.
    shell.set_file_dialog_open(True)
    shell._background_stopped()
    shell.set_file_dialog_open(False)
    assert not shell.is_closed and store.list()
    assert _end(shell, qtbot).cancel.called
    qtbot.waitUntil(lambda: bool(shell.question))
    click(shell, "question_cancel")
    shell.exit_application()
    assert shell.question
    click(shell, "question_cancel")


def test_windows_is_stopped_also_during_an_update(translated: Shell, qtbot: QtBot) -> None:
    shell = translated
    # The user has agreed to lose the file, but only for the update.
    shell._when_restartable(shell.updates.start)
    assert _end(shell, qtbot).cancel.called
    qtbot.waitUntil(lambda: bool(shell.question) or bool(shell.updates.stage))
    shell.updates.dismiss()


def test_a_refused_update_leaves_the_file_protected(
    translated: Shell, store: RecoveryStore
) -> None:
    shell = translated
    open_page(shell, "settings")
    shell.settings.edit("retries", 1)
    shell._when_restartable(shell.updates.start)
    click(shell, "question_cancel")
    shell.exit_application()
    assert shell.question["title"] == "Save the translation before you exit?" and store.list()
    click(shell, "question_cancel")


def test_a_cancelled_save_returns_to_the_edited_settings(translated: Shell, qtbot: QtBot) -> None:
    shell = translated
    open_page(shell, "settings")
    settings = shell.window.property("page")
    shell.settings.edit("retries", 1)
    assert shell.settings.dirty
    shell.exit_application()
    click(shell, "question_save")
    _finish_dialog(shell, None)
    assert shell.window.property("page") == settings and shell.settings.dirty


def test_a_copy_in_use_stays_in_the_list(
    shell: Shell,
    qtbot: QtBot,
    leave: Leave,
    store: RecoveryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dlx_tray.services import recovery

    monkeypatch.setattr(recovery, "_PATIENCE", 0.1)
    leave("one.txt")
    _load(shell, qtbot)
    [file] = store.list()
    with file.content.open("rb"):
        shell.recovery.delete(file.key)
        qtbot.waitUntil(lambda: bool(shell.recovery.problem))
        assert shell.recovery.files
    shell.recovery.delete(file.key)
    qtbot.waitUntil(lambda: not shell.recovery.files)
    assert not store.list() and not shell.recovery.problem


def test_an_open_dialog_does_not_lose_the_offer(shell: Shell, qtbot: QtBot, leave: Leave) -> None:
    leave("one.txt")
    shell.set_file_dialog_open(True)
    shell.dialog_changed.emit()
    _load(shell, qtbot)
    assert shell.window.property("page") == 0
    shell.set_file_dialog_open(False)
    shell.dialog_changed.emit()
    qtbot.waitUntil(lambda: shell.window.property("page") == 1)


def test_the_focus_stays_on_the_page_after_a_deletion(
    shell: Shell, qtbot: QtBot, leave: Leave
) -> None:
    leave("one.txt", "two.txt", "three.txt")
    _load(shell, qtbot)
    shell.ask_to_delete_recovered([shell.recovery.files[0]["key"]])
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: len(shell.recovery.files) == 2)
    qtbot.waitUntil(item(shell, "recovered_save").hasActiveFocus)
    # A copy that is removed late does not take the focus from the next question.
    first, second = (file["key"] for file in shell.recovery.files)
    shell.ask_to_delete_recovered([first])
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    shell.recovery.delete(second)
    qtbot.waitUntil(lambda: len(shell.recovery.files) == 1)
    qtbot.wait(20)
    assert item(shell, "question_cancel").hasActiveFocus()
    click(shell, "question_cancel")


def test_a_refused_exit_for_an_update_protects_the_file_again(
    translated: Shell, store: RecoveryStore
) -> None:
    shell = translated
    shell._update_discards = True
    open_page(shell, "settings")
    # Edited while the exit was waiting for DLX.
    shell.settings.edit("retries", 1)
    shell.exit_application()
    assert shell.question["title"] == "Discard changes?"
    click(shell, "question_cancel")
    shell.settings.discard()
    shell.exit_application()
    assert shell.question["title"] == "Save the translation before you exit?" and store.list()
    click(shell, "question_cancel")
