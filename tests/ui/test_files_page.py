"""Open, translate and save files on the QML page with a scripted DLX server."""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from threading import Event
from zipfile import ZipFile

import pytest
from docx import Document
from PySide6.QtCore import QMimeData, QObject, QPointF, Qt, QUrl
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QIcon,
    QPixmap,
)
from PySide6.QtQml import QQmlProperty
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import choose_file, click, file_result, item

from dlx_tray.config import UiLanguage
from dlx_tray.core.models import (
    Formality,
    GlossaryEntry,
    Language,
    NoteKind,
    PhilologicalNote,
    TranslationResult,
)
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.glossary import Glossary
from dlx_tray.ui import file_controller
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import FileJobResult, TranslationWorker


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
    # An image belongs to another page.
    assert not _drop(shell, source, other) and not _drop(shell, tmp_path / "old.doc")
    assert _drop(shell, source)
    assert item(shell, "nav_files").property("checked")
    _idle(shell, qtbot)
    assert _text(shell, "file_name") == source.name
    assert shell.window.title().startswith(f"{source.name} — DLX Tray")
    assert _text(shell, "result_line") == "The translated file will appear here"
    assert _text(shell, "file_line") == "Characters: 55 · 1 KB"
    assert not item(shell, "save_file").isVisible() and not item(shell, "swap").isEnabled()

    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not _drop(shell, source, over="file_name")
    _idle(shell, qtbot)
    assert _text(shell, "result_line") == "Translated. Not saved yet."
    assert _text(shell, "result_name") == "джерело-translated.TXT"
    assert shell.suggested_url().fileName() == "джерело-translated.TXT"

    destination = tmp_path / "переклад.txt"
    destination.write_bytes(b"old")
    choose_file(shell, "save_dialog", destination.with_suffix(""))
    assert _text(shell, "question_text") == "Replace the existing file переклад.txt?"
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert destination.read_bytes() == b"old" and not shell.dialog_open
    choose_file(shell, "save_dialog", destination.with_suffix(""))
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    _idle(shell, qtbot)
    assert destination.read_bytes() == f"[UK] {text}".encode()
    assert _text(shell, "result_line") == shell.status.text == "Translation saved."
    assert _text(shell, "result_name") == "переклад.txt"
    click(shell, "close_file")
    assert item(shell, "open_file").isVisible() and not shell.window.title().startswith("дж")


def test_text_and_file_are_translated_side_by_side(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = connected
    path = tmp_path / "notes.txt"
    path.write_bytes(b"File")
    for key in (Qt.Key.Key_D, Qt.Key.Key_R):
        QTest.keyClick(shell.window, key)
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")
    click(shell, "nav_text")
    assert _text(shell, "source_text") == "dr"
    assert not item(shell, "source_text").property("readOnly")
    assert _text(shell, "counter") == "Characters: 2"
    _translate(shell, qtbot, "translate")
    assert _text(shell, "result_text") == "[UK] dr"
    # The text left the file translation alone.
    click(shell, "nav_files")
    assert file_result(shell) == "[UK] File"
    assert _text(shell, "result_line") == "Translated. Not saved yet."
    assert shell.files.can_save

    # Another page opened during a translation takes over once it ends.
    release, translate = Event(), TranslationWorker._translate_file

    def wait_and_translate(worker: TranslationWorker, source: SourceFile) -> FileJobResult:
        release.wait(10)
        return translate(worker, source)

    monkeypatch.setattr(TranslationWorker, "_translate_file", wait_and_translate)
    click(shell, "file_translate")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    assert shell.is_busy
    click(shell, "nav_text")
    assert not item(shell, "translate").isEnabled() and not _text(shell, "counter")
    assert item(shell, "source_text").property("readOnly")
    release.set()
    _idle(shell, qtbot)
    assert _text(shell, "result_text") == "[UK] dr"
    assert file_result(shell) == "[UK] File"
    assert _text(shell, "counter") == "Characters: 2"
    assert item(shell, "translate").isEnabled()


def test_unsaved_translation_is_protected(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = connected
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_bytes(b"First")
    second.write_bytes(b"Second")
    choose_file(shell, "open_dialog", first)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")

    def refuse(action: Callable[[], object]) -> None:
        action()
        qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
        assert "has not been saved" in _text(shell, "question_text")
        QTest.keyClick(shell.window, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: not item(shell, "question_cancel").isVisible())
        assert file_result(shell) == "[UK] First" and shell.files.unsaved

    refuse(lambda: choose_file(shell, "open_dialog", second))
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


@pytest.mark.parametrize(
    ("name", "content", "result"),
    [
        ("film.srt", "1\n00:00:01,000 --> 00:00:02,000\nText\n", "Subtitles (*.srt)"),
        ("guide.md", "# Text\n", "Markdown document (*.md)"),
    ],
)
def test_text_formats_are_opened_and_saved(
    shell: Shell, qtbot: QtBot, tmp_path: Path, name: str, content: str, result: str
) -> None:
    source = tmp_path / name
    source.write_bytes(content.encode())
    choose_file(shell, "open_dialog", source)
    _idle(shell, qtbot)
    assert shell.save_filters == [result, "Text file (*.txt)"]

    preview = JobResult(content.replace("Text", "Wort"), Language.EN)
    shell.translation._show_finished(FileJobResult(preview, ("Wort",)))
    choose_file(shell, "save_dialog", tmp_path / f"out{source.suffix}")
    _idle(shell, qtbot)

    assert (tmp_path / f"out{source.suffix}").read_text("utf-8") == preview.text
    assert source.read_bytes() == content.encode()


def test_a_workbook_warns_about_formulas_that_look_for_words(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    book = Path(__file__).parents[1] / "fixtures" / "garden.xlsx"
    choose_file(shell, "open_dialog", book)
    _idle(shell, qtbot)
    assert shell.save_filters == ["Excel workbook (*.xlsx)"]
    assert not item(shell, "file_formulas").isVisible()

    path = tmp_path / "search.xlsx"
    with ZipFile(book) as source, ZipFile(path, "w") as copy:
        for name in source.namelist():
            copy.writestr(
                name, source.read(name).replace(b"SUM(B2:B4)", b'COUNTIF(A2:A4,"Red tulip")')
            )
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    assert item(shell, "file_formulas").isVisible()


def test_word_export_offers_notes(shell: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    document.add_paragraph("Text")
    document.save(str(source))
    choose_file(shell, "open_dialog", source)
    _idle(shell, qtbot)
    assert shell.save_filters == ["Word document (*.docx)", "Text file (*.txt)"]
    notes = ((PhilologicalNote(NoteKind.IDIOM, "A note"),),)
    preview = JobResult("Текст", Language.EN, segment_notes=notes)
    shell.translation._show_finished(FileJobResult(preview, ("Текст",)))
    for with_notes in (True, False):
        destination = tmp_path / f"{with_notes}.docx"
        choose_file(shell, "save_dialog", destination)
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


def test_empty_page_leaves_the_text_draft_alone(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = connected
    requests: list[str] = []
    shell.translation.started.connect(lambda: requests.append("started"))
    QTest.keyClick(shell.window, Qt.Key.Key_D)
    click(shell, "nav_files")
    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not requests and not shell.is_busy

    path = tmp_path / "notes.txt"
    path.write_bytes(b"File")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    click(shell, "close_file")
    assert item(shell, "open_file").hasActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not requests and not shell.is_busy
    click(shell, "nav_text")
    assert _text(shell, "source_text") == "d" and item(shell, "translate").isEnabled()


def test_detected_language_belongs_to_its_page(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = connected
    path = tmp_path / "notes.txt"
    path.write_bytes(b"File")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    click(shell, "nav_text")
    item(shell, "source_text").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_D)
    _translate(shell, qtbot, "translate")
    assert shell.translation.detected_source is not None
    click(shell, "nav_files")
    assert shell.translation.detected_source is None
    click(shell, "nav_text")
    assert shell.translation.detected_source is not None and shell.translation.can_swap
    # Another target language needs another translation.
    click(shell, "nav_files")
    shell.translation.choose_target("DE")
    click(shell, "nav_text")
    assert shell.translation.detected_source is None


def test_open_file_dialog_keeps_the_app_open(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = connected
    path = tmp_path / "notes.txt"
    path.write_bytes(b"File")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")
    shell.set_file_dialog_open(True)
    shell.exit_application()
    assert not shell.question and not shell.window.close() and not shell.is_closed
    shell.set_file_dialog_open(False)

    # A second question replaces the first one together with the exit that caused it.
    shell.exit_application()
    assert shell.question["title"] == "Save the translation before you exit?"
    path.with_name("taken.txt").write_bytes(b"old")
    shell.files.save(path.with_name("taken"), ".txt")
    assert shell.question["title"] == "Replace file?"
    shell.answer_question(True, False)
    _idle(shell, qtbot)
    assert path.with_name("taken.txt").read_bytes() == b"[UK] File"
    assert not shell.is_closed and not shell._exit_requested


def test_a_chosen_format_names_the_file_and_its_drawing(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = connected
    source = tmp_path / "tour.docx"
    document = Document()
    document.add_paragraph("Boats leave")
    document.save(str(source))
    choose_file(shell, "open_dialog", source)
    _idle(shell, qtbot)
    assert not item(shell, "file_format").isVisible()
    _translate(shell, qtbot, "file_translate")
    picker = item(shell, "file_format")
    assert picker.isVisible() and picker.property("displayText") == "DOCX · as the original"
    assert not item(shell, "show_in_folder").isVisible()

    picker.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    assert shell.files.format == ".txt" and shell.files.result_kind == "txt"
    assert _text(shell, "result_name") == "tour-translated.txt"
    assert shell.save_filters[0] == "Text file (*.txt)"
    choose_file(shell, "save_dialog", tmp_path / "Тури")
    _idle(shell, qtbot)
    assert (tmp_path / "Тури.txt").read_text("utf-8") == "[UK] Boats leave"
    assert _text(shell, "result_name") == "Тури.txt"
    assert _text(shell, "result_line") == "Translation saved."

    opened: list[Path] = []
    monkeypatch.setattr(file_controller, "select_in_explorer", opened.append)
    click(shell, "show_in_folder")
    assert opened == [tmp_path / "Тури.txt"]
    (tmp_path / "Тури.txt").unlink()
    click(shell, "show_in_folder")
    assert len(opened) == 1 and "no longer" in _text(shell, "file_problem")

    # The other format has not been saved, but nothing is lost with it.
    shell.files.choose_format(".docx")
    assert _text(shell, "result_line") == "Translated. Not saved yet."
    assert not item(shell, "show_in_folder").isVisible() and not shell.files.unsaved
    click(shell, "close_file")
    assert item(shell, "open_file").isVisible()


def test_problems_stand_on_the_page(connected: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    shell = connected
    empty, good = tmp_path / "empty.txt", tmp_path / "good.txt"
    empty.write_text(" ", encoding="utf-8")
    good.write_text("Good", encoding="utf-8")
    choose_file(shell, "open_dialog", empty)
    _idle(shell, qtbot)
    message = "empty.txt: The file contains no text to translate."
    assert _text(shell, "file_problem") == message and item(shell, "open_file").isVisible()
    choose_file(shell, "open_dialog", good)
    _idle(shell, qtbot)
    assert not item(shell, "file_problem").isVisible()
    choose_file(shell, "open_dialog", empty)
    _idle(shell, qtbot)
    # The open file stays, and the page tells which one was meant.
    assert _text(shell, "file_name") == "good.txt" and _text(shell, "file_problem") == message
    _translate(shell, qtbot, "file_translate")
    assert not item(shell, "file_problem").isVisible()
    choose_file(shell, "save_dialog", good)
    _idle(shell, qtbot)
    assert _text(shell, "file_problem") == "Choose a different name to keep the original file."


def test_progress_fills_the_drawing_and_cancel_empties_it(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    reached, release = Event(), Event()

    class Slow:
        name = "slow"

        def translate(
            self,
            texts: Sequence[str],
            source: Language,
            target: Language,
            formality: Formality = Formality.DEFAULT,
        ) -> list[TranslationResult]:
            if texts[0].startswith("C"):
                reached.set()
                assert release.wait(5)
            return [TranslationResult(text.upper(), Language.EN, self.name) for text in texts]

    shell.set_dlx_connection("", TranslationJob(translator=Slow(), max_units=10, request_delay=0))
    path = tmp_path / "parts.txt"
    path.write_text("Aaaaaaaa\n\nBbbbbbbb\n\nCccccccc\n\nDddddddd", encoding="utf-8")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    try:
        click(shell, "file_translate")
        qtbot.waitUntil(reached.is_set)
        qtbot.waitUntil(lambda: _text(shell, "result_line") == "Translating… 50%")
        assert item(shell, "result_name").parentItem().parentItem().property("filled") == 0.5
        assert not item(shell, "file_format").isVisible()
        click(shell, "cancel")
    finally:
        release.set()
    _idle(shell, qtbot)
    assert _text(shell, "result_line") == "The translated file will appear here"
    assert not shell.files.can_save and not item(shell, "save_file").isVisible()


def test_skipped_parts_are_named(shell: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("One\n\nTwo", encoding="utf-8")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    preview = JobResult("Eins\n\nTwo", Language.EN, chunk_providers=("dlx", None))
    shell.translation._show_finished(FileJobResult(preview, ("Eins", "Two")))
    assert "source language: 1." in _text(shell, "file_skipped")


def test_other_languages_and_terms_offer_a_new_translation(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = connected
    path = tmp_path / "notes.txt"
    path.write_text("The harbour is old.", encoding="utf-8")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")
    note = item(shell, "file_outdated")
    assert not note.isVisible()
    # The detected language is the one of this translation.
    shell.translation.choose_source("EN")
    assert not note.isVisible()
    shell.translation.choose_target("DE")
    assert note.isVisible()
    assert note.property("text") == "Language of this translation: Ukrainian."
    shell.translation.choose_target("UK")
    assert not note.isVisible()

    glossary = Glossary("Sea", Language.EN, Language.UK, id=1)
    shell.glossary.use((glossary, (GlossaryEntry("harbour", "гавань"),)))
    qtbot.waitUntil(note.isVisible)
    assert note.property("text") == "Translated with other terms."
    assert file_result(shell) == "[UK] The harbour is old."
    click(shell, "file_translate_again")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    _idle(shell, qtbot)
    assert "гавань" in file_result(shell)
    assert not note.isVisible() and not item(shell, "file_terms").isVisible()
    # Another glossary leaves the text, so only the line about missing terms changes.
    shell.glossary.set_paused(True)
    qtbot.waitUntil(note.isVisible)


@pytest.mark.parametrize("language", ["en", "uk"])
@pytest.mark.parametrize("size", [(640, 480), (900, 600), (1536, 816)])
def test_drawings_have_one_size_and_notes_fit(
    qapp: QApplication,
    connected: Shell,
    qtbot: QtBot,
    tmp_path: Path,
    language: UiLanguage,
    size: tuple[int, int],
) -> None:
    shell = connected
    path = tmp_path / "A very long name of a file about the harbour and its old quay.txt"
    path.write_text("Text", encoding="utf-8")
    shell.window.resize(*size)
    with interface_language(qapp, language):
        shell._engine.retranslate()
        choose_file(shell, "open_dialog", path)
        _idle(shell, qtbot)
        _translate(shell, qtbot, "file_translate")
        shell.files.save(tmp_path / "missing" / "x.txt", ".txt")
        _idle(shell, qtbot)
        QTest.qWait(50)
        names = ("file_name", "result_name")
        cards = [item(shell, name).parentItem().parentItem() for name in names]
        heights = {
            child.height()
            for card in cards
            for child in card.childItems()
            if child.metaObject().className() == "QQuickLoader"
        }
        assert len(heights) == 1
        save, sheet = item(shell, "save_file"), item(shell, "page_view")
        lower = save.mapToItem(sheet, QPointF(0, save.height())).y()
        assert item(shell, "file_problem").isVisible() and lower <= sheet.property("contentHeight")


def test_a_language_on_the_empty_page_keeps_the_focus(shell: Shell, qtbot: QtBot) -> None:
    click(shell, "nav_files")
    target = item(shell, "target_languages")
    target.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    QTest.qWait(20)
    assert shell.selected_languages[1] is not Language.UK
    assert target.hasActiveFocus() and not item(shell, "open_file").hasActiveFocus()


def test_pages_keep_their_own_language_while_a_file_opens(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = connected
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_text("First", encoding="utf-8")
    second.write_text("Second", encoding="utf-8")
    shell.translation.replace_text(shell.translation.source_document, "Text")
    _translate(shell, qtbot, "translate")
    assert shell.translation.detected_source is Language.EN
    choose_file(shell, "open_dialog", first)
    _idle(shell, qtbot)
    _translate(shell, qtbot, "file_translate")
    shell.files.unsaved = False
    assert shell.translation.detected_source is Language.EN

    release, read = Event(), file_controller.SourceFile.read

    def slowly(path: Path) -> object:
        assert release.wait(5)
        return read(path)

    monkeypatch.setattr(file_controller.SourceFile, "read", slowly)
    choose_file(shell, "open_dialog", second)
    click(shell, "nav_text")
    release.set()
    _idle(shell, qtbot)
    assert shell.translation.detected_source is Language.EN and shell.translation.can_swap
    click(shell, "nav_files")
    assert _text(shell, "file_name") == "second.txt"
    assert shell.translation.detected_source is None


def test_the_dialog_starts_with_the_chosen_format(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "guide.md"
    path.write_text("# Text", encoding="utf-8")
    choose_file(shell, "open_dialog", path)
    _idle(shell, qtbot)
    shell.translation._show_finished(FileJobResult(JobResult("# T", Language.EN), ("T",)))
    dialog = shell.window.findChild(QObject, "save_dialog")
    assert dialog is not None
    chosen = QQmlProperty(dialog, "selectedNameFilter.index")
    assert chosen.write(1)
    choose_file(shell, "save_dialog", tmp_path / "one")
    _idle(shell, qtbot)
    assert (tmp_path / "one.txt").exists() and shell.files.format == ".txt"
    QTest.keyClick(shell.window, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert chosen.read() == 0
    choose_file(shell, "save_dialog", tmp_path / "two")
    _idle(shell, qtbot)
    assert (tmp_path / "two.txt").exists()


@pytest.mark.parametrize("language", ["en", "uk"])
def test_several_notes_scroll_in_the_smallest_window(
    qapp: QApplication, shell: Shell, qtbot: QtBot, tmp_path: Path, language: UiLanguage
) -> None:
    path = tmp_path / "search.xlsx"
    with (
        ZipFile(Path(__file__).parents[1] / "fixtures" / "garden.xlsx") as source,
        ZipFile(path, "w") as copy,
    ):
        for name in source.namelist():
            copy.writestr(
                name, source.read(name).replace(b"SUM(B2:B4)", b'COUNTIF(A2:A4,"Red tulip")')
            )
    shell.window.resize(640, 480)
    with interface_language(qapp, language):
        shell._engine.retranslate()
        choose_file(shell, "open_dialog", path)
        _idle(shell, qtbot)
        assert shell.files.file is not None
        words = shell.files.file.segments
        preview = JobResult("x", Language.EN, chunk_providers=("dlx", None))
        shell.translation._show_finished(FileJobResult(preview, words))
        shell.translation.choose_target("DE")
        shell.files.save(tmp_path / "missing" / "x.xlsx", ".xlsx")
        _idle(shell, qtbot)
        QTest.qWait(80)
        notes = ("file_problem", "file_skipped", "file_formulas", "file_outdated")
        assert all(item(shell, name).isVisible() for name in notes)
        name, save = item(shell, "result_name"), item(shell, "save_file")
        card = name.parentItem().parentItem()
        assert name.mapToItem(card, QPointF(0, 0)).y() >= 40
        view = item(shell, "page_view")
        assert view.property("contentHeight") > view.height()
        lower = save.mapToItem(view, QPointF(0, save.height())).y() + view.property("contentY")
        assert lower <= view.property("contentHeight") - 10


def test_the_page_names_what_stays_in_the_original_language(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    choose_file(shell, "open_dialog", Path(__file__).parents[1] / "fixtures" / "garden.xlsx")
    _idle(shell, qtbot)
    # Only a translation can lack something.
    assert not item(shell, "file_left").isVisible()
    assert shell.files.file is not None
    words = shell.files.file.segments
    shell.translation._show_finished(FileJobResult(JobResult("x", Language.EN), words))
    note = item(shell, "file_left")
    assert note.isVisible()
    assert note.property("text") == "Not translated: text boxes: 1, charts: 1, comments: 2."
    click(shell, "file_left_details")
    assert shell.dialog_open
    qtbot.waitUntil(item(shell, "left_close").hasActiveFocus)
    click(shell, "left_close")
    assert not shell.dialog_open
    qtbot.waitUntil(lambda: not shell.window.findChildren(QQuickItem, "left_close"))


def test_every_kind_that_stays_has_a_name_and_a_reason(shell: Shell, tmp_path: Path) -> None:
    path = tmp_path / "one.txt"
    path.write_text("One")
    kinds = ["formulas", "fields", "comments", "charts", "diagrams", "choices", "boxes", "other"]
    shell.files.file = replace(SourceFile.read(path), left=tuple((kind, 1) for kind in kinds))
    parts = shell.files.left
    assert len({part["name"] for part in parts}) == len(kinds)
    assert all(part["reason"] for part in parts)
