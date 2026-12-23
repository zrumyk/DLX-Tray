"""Open, translate and save files on the QML page with a scripted DLX server."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from docx import Document
from PySide6.QtCore import QMetaObject, QMimeData, QObject, QPointF, Qt, QUrl
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QGuiApplication,
    QIcon,
    QPixmap,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import click, item

from dlx_tray.core.models import Language, NoteKind, PhilologicalNote
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import FileJobResult


@pytest.fixture
def connected(shell: Shell, fake_dlx: FakeDLXFactory) -> Iterator[Shell]:
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        shell.set_dlx_connection(
            "DLX ready", TranslationJob(translator=translator, request_delay=0)
        )
        yield shell


def _drop(shell: Shell, *paths: Path, over: str = "source_pane") -> bool:
    target = item(shell, over)
    position = target.mapToScene(QPointF(target.width() / 2, target.height() / 2))
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
    button, modifier = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier
    enter = QDragEnterEvent(position.toPoint(), actions, data, button, modifier)
    QApplication.sendEvent(shell.window, enter)
    if not enter.isAccepted():
        QApplication.sendEvent(shell.window, QDragLeaveEvent())
        return False
    drop = QDropEvent(position, actions, data, button, modifier)
    QApplication.sendEvent(shell.window, drop)
    assert drop.isAccepted() and drop.dropAction() == Qt.DropAction.CopyAction
    return True


def _choose(shell: Shell, dialog: str, path: Path) -> None:
    """Accept a file dialog, which the offscreen platform cannot show."""
    found = shell.window.findChild(QObject, dialog)
    assert found is not None
    found.setProperty("selectedFile", QUrl.fromLocalFile(str(path)))
    QMetaObject.invokeMethod(found, "accepted")


def _idle(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not shell.is_busy)


def _translate(shell: Shell, qtbot: QtBot, name: str) -> None:
    click(shell, name)
    assert shell.is_busy
    _idle(shell, qtbot)


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


@pytest.mark.filterwarnings(
    "ignore:Function.*QDragEnterEvent.*marked as deprecated:DeprecationWarning"
)
@pytest.mark.parametrize("encoding", ["cp1251", "utf-16"])
def test_dropped_file_is_translated_and_saved(
    connected: Shell, qtbot: QtBot, tmp_path: Path, encoding: str
) -> None:
    shell = connected
    text = "Сьогодні читаємо українською та перекладаємо цей текст.\r\n\r\n"
    source, other = tmp_path / "джерело.TXT", tmp_path / "picture.png"
    source.write_bytes(text.encode(encoding))
    other.write_bytes(b"")
    assert not _drop(shell, other) and not _drop(shell, source, source)
    assert _drop(shell, source)
    assert item(shell, "nav_files").property("checked")
    _idle(shell, qtbot)
    assert _text(shell, "file_name") == source.name
    assert shell.window.title().startswith(f"{source.name} — DLX Tray")
    assert _text(shell, "file_progress") == "Not translated yet"
    assert _text(shell, "file_counter") == "File translation"
    assert _text(shell, "file_source_text") == text.replace("\r\n", "\n")
    assert item(shell, "file_source_text").property("readOnly")
    assert not item(shell, "save_file").isEnabled() and not item(shell, "swap").isEnabled()

    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not _drop(shell, source, over="file_source_pane")
    _idle(shell, qtbot)
    assert _text(shell, "file_progress") == "Translated. Not saved yet."
    click(shell, "file_copy_result")
    assert QGuiApplication.clipboard().text() == f"[UK] {text}".replace("\r\n", "\n")
    assert shell.suggested_url().fileName() == "джерело-translated.txt"

    destination = tmp_path / "переклад.txt"
    destination.write_bytes(b"old")
    _choose(shell, "save_dialog", destination.with_suffix(""))
    assert _text(shell, "question_text") == "Replace the existing file переклад.txt?"
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert destination.read_bytes() == b"old" and not shell.dialog_open
    _choose(shell, "save_dialog", destination.with_suffix(""))
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    _idle(shell, qtbot)
    assert destination.read_bytes() == f"[UK] {text}".encode()
    assert _text(shell, "file_progress") == shell.status.text == "Translation saved."
    click(shell, "close_file")
    assert item(shell, "open_file").isVisible() and not shell.window.title().startswith("дж")


def test_text_and_file_are_translated_side_by_side(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = connected
    path = tmp_path / "notes.txt"
    path.write_bytes(b"File")
    for key in (Qt.Key.Key_D, Qt.Key.Key_R):
        QTest.keyClick(shell.window, key)
    _choose(shell, "open_dialog", path)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")
    click(shell, "nav_text")
    assert _text(shell, "source_text") == "dr"
    assert not item(shell, "source_text").property("readOnly")
    assert _text(shell, "counter") == "2 characters · 1 chunks"
    _translate(shell, qtbot, "translate")
    assert _text(shell, "result_text") == "[UK] dr"
    # The text left the file translation alone.
    click(shell, "nav_files")
    assert _text(shell, "file_result_text") == "[UK] File"
    assert _text(shell, "file_progress") == "Translated. Not saved yet."
    assert shell.files.can_save

    # Another page opened during a translation takes over once it ends.
    click(shell, "file_translate")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    assert shell.is_busy
    click(shell, "nav_text")
    assert not item(shell, "translate").isEnabled() and not _text(shell, "counter")
    assert item(shell, "source_text").property("readOnly")
    _idle(shell, qtbot)
    assert _text(shell, "result_text") == "[UK] dr"
    assert _text(shell, "file_result_text") == "[UK] File"
    assert _text(shell, "counter") == "2 characters · 1 chunks"
    assert item(shell, "translate").isEnabled()


def test_unsaved_translation_is_protected(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = connected
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_bytes(b"First")
    second.write_bytes(b"Second")
    _choose(shell, "open_dialog", first)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")

    def refuse(action: Callable[[], object]) -> None:
        action()
        qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
        assert "has not been saved" in _text(shell, "question_text")
        QTest.keyClick(shell.window, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: not item(shell, "question_cancel").isVisible())
        assert _text(shell, "file_result_text") == "[UK] First" and shell.files.unsaved

    refuse(lambda: _choose(shell, "open_dialog", second))
    refuse(lambda: click(shell, "close_file"))
    refuse(lambda: click(shell, "file_translate"))
    refuse(shell.window.close)
    # A declined exit must not make a later close exit the app.
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    assert shell.enable_tray(QIcon(icon), lambda: 0.0)
    shell.window.close()
    assert not shell.window.isVisible() and not shell.dialog_open
    refuse(shell.exit_application)
    assert shell.window.isVisible()
    shell.window.close()
    assert not shell.window.isVisible() and not shell.is_closed

    shell.exit_application()
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    with qtbot.waitSignal(shell.closed):
        click(shell, "question_accept")
    assert shell.is_closed


def test_word_export_offers_notes(shell: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    document.add_paragraph("Text")
    document.save(str(source))
    _choose(shell, "open_dialog", source)
    _idle(shell, qtbot)
    assert shell.save_filters == ["Word document (*.docx)"]
    notes = ((PhilologicalNote(NoteKind.IDIOM, "A note"),),)
    preview = JobResult("Текст", Language.EN, segment_notes=notes)
    shell.translation._show_finished(FileJobResult(preview, ("Текст",)))
    for with_notes in (True, False):
        destination = tmp_path / f"{with_notes}.docx"
        _choose(shell, "save_dialog", destination)
        qtbot.waitUntil(item(shell, "question_accept").hasActiveFocus)
        option = item(shell, "question_option")
        assert option.isVisible() and not option.property("checked")
        if with_notes:
            click(shell, "question_option")
        # Enter saves, as in the options themselves nothing can be lost.
        item(shell, "question_accept").forceActiveFocus()
        QTest.keyClick(shell.window, Qt.Key.Key_Return)
        _idle(shell, qtbot)
        assert len(list(Document(str(destination)).comments)) == with_notes
        qtbot.waitUntil(lambda: not item(shell, "question_cancel").isVisible())
