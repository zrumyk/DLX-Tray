"""Open, translate and export files through the controller, without a window."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from docx import Document
from PySide6.QtGui import QTextCursor, QTextDocument
from pytestqt.qtbot import QtBot
from tests.conftest import FIXTURES_DIR
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.fakes.pdf_files import make_pdf

from dlx_tray.core.models import DEFAULT_TRANSLATION_OPTIONS, Language, NoteKind, PhilologicalNote
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.ui.file_controller import Confirmation, FileController
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.translation_controller import TranslationController, document_text
from dlx_tray.ui.workers import FileJobResult


class _Files:
    """A file controller with the answers a user would give."""

    def __init__(self, qtbot: QtBot, job: TranslationJob | None) -> None:
        self._qtbot = qtbot
        self.operations = Operations()
        self.translation = TranslationController(
            self.operations, QTextDocument(), QTextDocument(), job=job, target=Language.UK
        )
        self.files = FileController(self.operations, self.translation, QTextDocument)
        self.messages: list[str] = []
        self.questions: list[tuple[Confirmation, str]] = []
        self.accept = True
        self.files.message_changed.connect(self.messages.append)
        self.files.confirmation_requested.connect(self._answer)

    def _answer(self, question: Confirmation, name: str) -> None:
        self.questions.append((question, name))
        self.files.answer(self.accept)

    @property
    def source(self) -> str:
        """The segments of the file, or the text draft without one."""
        file = self.files.file
        if file is not None:
            assert self.translation.source_document.isEmpty()
            return file.assemble(file.segments)
        return document_text(self.translation.source_document)

    @property
    def result(self) -> str:
        if self.files.file is not None:
            done = self.files._translated
            return done.result.preview.text if done is not None else ""
        return document_text(self.translation.result_document)

    def wait(self) -> None:
        self._qtbot.waitUntil(lambda: not self.operations.is_busy)

    def open(self, path: Path) -> None:
        self.files.open(path)
        self.wait()

    def translate(self) -> None:
        assert self.files.file is not None
        self.translation.translate(
            self.files.file, *self.translation.languages, DEFAULT_TRANSLATION_OPTIONS
        )
        self.wait()

    def save(self, path: Path, extension: str = ".txt") -> str:
        self.files.save(path, extension)
        self.wait()
        return self.messages[-1]


type MakeFiles = Callable[..., _Files]


@pytest.fixture
def make(qtbot: QtBot) -> Iterator[MakeFiles]:
    made: list[_Files] = []

    def create(job: TranslationJob | None = None) -> _Files:
        made.append(_Files(qtbot, job))
        return made[-1]

    yield create
    for files in made:
        files.operations.shut_down()


def test_text_file_round_trip(make: MakeFiles, fake_dlx: FakeDLXFactory, tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_bytes(b"One\r\n\r\nTwo\r\n")
    (tmp_path / "taken.txt").write_bytes(b"old")
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        view = make(TranslationJob(translator=translator, request_delay=0))
        view.open(source)
        files = view.files
        assert view.source == "One\r\n\r\nTwo\r\n"
        assert view.translation.counter_text == "File translation"
        assert files.can_close and not files.can_save and not view.translation.can_swap
        view.translate()
    assert files.can_save and files.unsaved
    assert files.suggested_destination == tmp_path / "source-translated.txt"
    assert view.save(source) == "Choose a different name to keep the original file."
    assert view.save(tmp_path / "copy.pdf") == "Choose a supported file extension (.txt)."
    assert "Could not save" in view.save(tmp_path / "missing" / "copy.txt")
    assert files.unsaved and not view.questions

    view.accept = False
    view.save(tmp_path / "taken")
    assert view.questions == [(Confirmation.REPLACE, "taken.txt")]
    assert (tmp_path / "taken.txt").read_bytes() == b"old"
    view.accept = True
    assert view.save(tmp_path / "taken") == "Translation saved."
    assert (tmp_path / "taken.txt").read_bytes() == b"[UK] One\r\n\r\n[UK] Two\r\n"
    assert source.read_bytes() == b"One\r\n\r\nTwo\r\n"
    assert files.can_save and not files.unsaved


def test_unsaved_translation_and_text_draft_are_protected(
    make: MakeFiles, fake_dlx: FakeDLXFactory, tmp_path: Path
) -> None:
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_bytes(b"First")
    second.write_bytes(b"Second")
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        view = make(TranslationJob(translator=translator, request_delay=0))
        draft = view.translation.source_document
        draft.setPlainText("Draft")
        cursor = QTextCursor(draft)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(" text")
        view.translation.result_document.setPlainText("Draft translation")
        view.open(first)
        view.translate()

    view.accept = False
    after: list[str] = []
    view.open(second)
    view.files.close(then=lambda: after.append("closed"))
    assert view.questions == [(Confirmation.DISCARD, "")] * 2 and not after
    assert (view.source, view.result) == ("First", "[UK] First")
    assert view.files.can_save

    view.accept = True
    view.open(second)
    assert view.source == "Second" and not view.result
    assert not view.files.unsaved
    view.files.close(then=lambda: after.append("closed"))
    assert after == ["closed"] and view.files.file is None
    assert (view.source, view.result) == ("Draft text", "Draft translation")
    draft.undo()
    assert view.source == "Draft"
    # Without a file the action runs at once.
    view.files.close(then=lambda: after.append("again"))
    assert after == ["closed", "again"]


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("empty.txt", b" \n", "The file contains no text to translate."),
        ("broken.docx", b"broken", "Could not open the file."),
        ("empty.pdf", make_pdf(b""), "This PDF has no extractable text layer."),
    ],
)
def test_open_failure_keeps_the_draft(
    make: MakeFiles, tmp_path: Path, name: str, content: bytes | None, message: str
) -> None:
    path = FIXTURES_DIR / name
    if content is not None:
        path = tmp_path / name
        path.write_bytes(content)
    view = make()
    view.translation.source_document.setPlainText("Draft")
    view.open(path)
    assert view.messages[-1].startswith(message)
    assert view.files.file is None and view.source == "Draft"


def test_word_notes_are_exported_only_on_request(make: MakeFiles, tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    document = Document()
    document.add_paragraph("Text")
    document.save(str(source))
    view = make()
    view.open(source)
    assert isinstance(view.files.file, SourceFile)
    notes = ((PhilologicalNote(NoteKind.IDIOM, "A note"),),)
    preview = JobResult("Текст", Language.EN, segment_notes=notes)
    view.translation._show_finished(FileJobResult(preview, ("Текст",)))
    asked: list[bool] = []
    view.files.export_options_requested.connect(lambda: asked.append(True))
    for with_notes in (False, True):
        destination = tmp_path / f"{with_notes}.docx"
        view.files.save(destination, ".docx")
        assert not view.operations.is_busy
        view.files.export(with_notes=with_notes)
        view.wait()
        assert len(list(Document(str(destination)).comments)) == with_notes
    assert asked == [True, True]
    # A late answer must not write to a path chosen for a closed file.
    late = tmp_path / "late.docx"
    view.files.save(late, ".docx")
    view.files.close()
    view.open(source)
    view.translation._show_finished(FileJobResult(preview, ("Текст",)))
    view.files.export(with_notes=True)
    assert not view.operations.is_busy
