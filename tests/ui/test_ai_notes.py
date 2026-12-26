"""The notes of AI: the list, the marks in the text and the notes of files."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import click, click_item, item, list_item, open_page, use_ai

from dlx_tray.core.models import (
    ContextBlock,
    IndexedResult,
    Language,
    NoteKind,
    PhilologicalNote,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
    TranslationOptions,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch
from dlx_tray.ui.notes_controller import NotesController
from dlx_tray.ui.shell import Shell

SOURCE = "The harbour wakes before the town. The quay smells of salt.\n\nMarta keeps a notebook."
RESULTS = {
    "The harbour wakes before the town. The quay smells of salt.": (
        "🌊 Гавань прокидається раніше за місто. Причал пахне сіллю.",
        (
            PhilologicalNote(NoteKind.IDIOM, "«прокидається»: образ збережено."),
            PhilologicalNote(NoteKind.ALTERNATIVE, "«Причал»: чи «набережна»."),
        ),
    ),
    "Marta keeps a notebook.": (
        "Марта веде зошит.",
        (PhilologicalNote(NoteKind.GRAMMAR, "keeps: теперішній час для звички."),),
    ),
}


class _Annotating:
    name = "cloud_ai"

    def __init__(self) -> None:
        self.calls = 0

    def translate_block(
        self,
        block: ContextBlock,
        source: Language,
        target: Language,
        options: TranslationOptions,
        dispatch: RequestDispatch,
    ) -> Sequence[IndexedResult]:
        self.calls += 1
        found = []
        for segment in block.segments:
            text, notes = RESULTS.get(segment.text, (segment.text.upper(), ()))
            notes = notes if options.include_notes else ()
            found.append(
                IndexedResult(segment.index, TranslationResult(text, None, self.name, notes))
            )
        return found


@pytest.fixture
def ai(shell: Shell) -> _Annotating:
    translator = _Annotating()
    job = TranslationJob(translator=translator, request_delay=0)
    use_ai(shell)
    shell.set_dlx_connection(
        "AI is ready", job, select_job=lambda options, _ai: replace(job, default_options=options)
    )
    return translator


def _translate(shell: Shell, qtbot: QtBot) -> None:
    click(shell, "ai_notes")
    shell.translation.source_document.setPlainText(SOURCE)
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.notes.has_notes
    QTest.qWait(50)


def _marks(shell: Shell) -> list[tuple[str, int]]:
    """The marks on the page with the numbers of their notes."""

    def search(parent: QQuickItem) -> list[QQuickItem]:
        found = [parent] if parent.objectName() in ("note_line", "note_sign") else []
        return found + [each for child in parent.childItems() for each in search(child)]

    marks = search(item(shell, "result_pane"))
    return [(mark.objectName(), mark.property("modelData")["note"]) for mark in marks]


def _show(source: str, target: str, *notes: str) -> NotesController:
    found = tuple(PhilologicalNote(NoteKind.IDIOM, note) for note in notes)
    controller = NotesController()
    segment = SegmentAnnotation(0, 0, (), (), found)
    annotations = TranslationAnnotations(StylisticRegister.NEUTRAL, (segment,))
    controller.show(annotations, source, target, False)
    return controller


@pytest.mark.parametrize(
    ("note", "place"),
    [
        ("«кіт»: a cat.", (6, 9)),
        # Twice in the paragraph, so nobody can tell which one is meant.
        ("«дім»: a house.", (0, 0)),
        ("«пес»: not there.", (0, 0)),
        ("Without a quotation.", (0, 0)),
        # The source first and then the translation.
        ("«cat» became «кіт».", (6, 9)),
        ("«»", (0, 0)),
        ("«кіт", (0, 0)),
    ],
)
def test_a_note_finds_its_words_only_if_they_are_clear(note: str, place: tuple[int, int]) -> None:
    notes = _show("x", "😀дім\r\nкіт дім", note)  # noqa: RUF001
    (mark,) = notes.marks(0, 100)
    # The emoji takes two places and the end of a line one.
    assert (mark["start"], mark["end"]) == place
    assert not notes.marks(50, 100)


def test_marks_and_the_list_show_each_other(shell: Shell, ai: _Annotating, qtbot: QtBot) -> None:
    shell.window.resize(1100, 700)
    # The panel has its place before there is anything to say.
    click(shell, "ai_notes")
    assert item(shell, "notes_placeholder").isVisible()
    QTest.qWait(50)
    left = item(shell, "result_pane").width()
    click(shell, "ai_notes")
    _translate(shell, qtbot)
    result = item(shell, "result_text")
    assert item(shell, "result_pane").width() == left
    assert not item(shell, "notes_placeholder").isVisible()
    assert sorted(set(_marks(shell))) == [("note_line", 0), ("note_line", 1), ("note_sign", 2)]
    # The marks are no part of the text.
    assert "прокидається" in result.property("text") and shell.notes.chosen == 0
    click(shell, "copy_result")
    assert QGuiApplication.clipboard().text() == result.property("text")

    text = result.property("text")
    place = QPointF()
    for name, note in (("Причал", 1), ("Марта", 2), ("прокидається", 0)):
        # Qt counts the emoji twice.
        position = text.index(name) + 3
        place = _place(result, position)
        QTest.mouseClick(
            shell.window,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            result.mapToScene(place).toPoint(),
        )
        assert shell.notes.chosen == note, name
    rows = item(shell, "notes_list")
    rows.forceActiveFocus()
    for key, note in ((Qt.Key.Key_Down, 1), (Qt.Key.Key_Down, 2), (Qt.Key.Key_Down, 2)):
        QTest.keyClick(shell.window, key)
        assert shell.notes.chosen == note
    assert rows.property("currentIndex") == 2
    # Nothing was sent for all of this.
    assert ai.calls == 1


def _place(editor: QQuickItem, position: int) -> QPointF:
    editor.setProperty("cursorPosition", 0)
    editor.setProperty("cursorPosition", position)
    place = editor.property("cursorRectangle").center()
    editor.setProperty("cursorPosition", 0)
    return place


def test_a_note_brings_its_place_into_sight(shell: Shell, ai: _Annotating, qtbot: QtBot) -> None:
    lines = "\n\n".join(f"Line {number}" for number in range(300))
    click(shell, "ai_notes")
    shell.translation.source_document.setPlainText(f"{lines}\n\nMarta keeps a notebook.")
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    QTest.qWait(50)
    # Only what is near the visible part has marks.
    assert not _marks(shell)
    shell.notes.choose(0)
    qtbot.waitUntil(lambda: _marks(shell) == [("note_sign", 0)])


def test_the_notes_can_be_hidden_and_come_back(shell: Shell, ai: _Annotating, qtbot: QtBot) -> None:
    _translate(shell, qtbot)
    click(shell, "notes_close")
    assert not shell.tools.include_notes and not item(shell, "notes_list").isVisible()
    assert not _marks(shell)
    # Hidden notes make no other translation, so nothing asks for a new one.
    assert not shell.text_made_differently
    click(shell, "ai_notes")
    assert item(shell, "notes_list").isVisible() and _marks(shell)
    assert not shell.text_made_differently and ai.calls == 1


def test_a_translation_without_notes_says_so(shell: Shell, ai: _Annotating, qtbot: QtBot) -> None:
    shell.window.resize(1100, 700)
    shell.translation.source_document.setPlainText("Other")
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    click(shell, "ai_notes")
    placeholder = item(shell, "notes_placeholder")
    assert placeholder.isVisible()
    assert placeholder.property("text") == "This translation has no notes."
    # Notes need a new request, and the user decides about it.
    assert shell.text_made_differently and ai.calls == 1
    # A narrow window has no place for an empty panel.
    shell.window.resize(640, 480)
    qtbot.waitUntil(lambda: not placeholder.isVisible())


def test_a_file_and_a_list_show_their_notes(
    shell: Shell, ai: _Annotating, qtbot: QtBot, tmp_path: Path
) -> None:
    shell.window.resize(1100, 700)
    open_page(shell, "files")
    use_ai(shell)
    click(shell, "ai_notes")
    paths = [tmp_path / name for name in ("one.txt", "two.txt")]
    paths[0].write_text(SOURCE, encoding="utf-8")
    paths[1].write_text("Other", encoding="utf-8")
    urls = [QUrl.fromLocalFile(str(path)) for path in paths]
    shell.open_file(urls[0])
    qtbot.waitUntil(lambda: shell.translation.can_translate)
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: shell.files.can_save)
    panel: QObject = item(shell, "file_notes_list")
    assert not panel.property("visible")
    click(shell, "file_notes")
    assert item(shell, "file_notes_title").property("text") == "Notes: 3"
    assert [row["paragraph"] for row in shell.files.notes] == [1, 1, 2]
    assert item(shell, "save_file").isVisible()
    # A narrow window shows the notes instead of the file.
    shell.window.resize(640, 480)
    qtbot.waitUntil(lambda: not item(shell, "save_file").isVisible())
    click(shell, "file_notes_close")
    assert item(shell, "save_file").isVisible() and item(shell, "file_notes").hasActiveFocus()
    shell.window.resize(1100, 700)

    shell.files.unsaved = False
    shell.close_file()
    shell.open_files(urls)
    queue = shell.files.queue
    qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["waiting"] * 2)
    click(shell, "list_translate")
    qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["done"] * 2)
    first, second = (entry.key for entry in queue.entries)
    assert len(queue.notes_of(first)) == 3 and not queue.notes_of(second)
    QTest.qWait(50)
    click_item(shell, list_item(shell, "file_rows", "row_notes"))
    assert panel.property("visible") and panel.property("count") == 3
    # The notes go together with their file.
    queue.discard([first])
    qtbot.waitUntil(lambda: not panel.property("visible"))
    queue.discard()
