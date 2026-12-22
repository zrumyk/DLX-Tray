"""Exercise document open, translation and export through the window."""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import httpx
import pytest
import respx
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QTextCursor
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox
from pytestqt.qtbot import QtBot
from tests.conftest import FIXTURES_DIR
from tests.fakes.fake_dlx import FakeDLXFactory

from dlx_tray.core.chunker import join, split
from dlx_tray.core.models import (
    NoteKind,
    PhilologicalNote,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
)
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.core.profiles import DLX_PROFILE
from dlx_tray.fileio.pdf_io import read_pdf
from dlx_tray.providers import deeplx
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.cache import TranslationCache
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.error_dialog import ErrorDialog
from dlx_tray.ui.main_window import MainWindow
from dlx_tray.ui.workers import FileJobResult


@pytest.fixture
def file_window(qtbot: QtBot) -> Iterator[Callable[[TranslationJob], MainWindow]]:
    windows: list[MainWindow] = []

    def make(job: TranslationJob) -> MainWindow:
        window = MainWindow(translation_job=job)
        windows.append(window)
        qtbot.addWidget(window)
        window.show()
        return window

    yield make
    for window in windows:
        window.stop_translation()


def _open(window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    window.open_file_action.trigger()
    qtbot.waitUntil(window.open_file_action.isEnabled, timeout=5000)


def _save(window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    window.save_file_action.trigger()
    qtbot.waitUntil(window.open_file_action.isEnabled, timeout=5000)


@pytest.mark.usefixtures("ai_available")
def test_ai_docx_sends_linked_paragraph_and_keeps_previews_and_history_plain(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    file_window: Callable[[TranslationJob], MainWindow],
    fake_dlx: FakeDLXFactory,
) -> None:
    file = tmp_path / "linked.docx"
    document = Document()
    paragraph = document.add_paragraph("See ")
    link = OxmlElement("w:hyperlink")
    link.set(qn("w:anchor"), "appendix")
    link.add_r().text = "the appendix"
    paragraph._p.append(link)
    paragraph.add_run(" for details.")
    document.add_paragraph("Second paragraph.")
    document.save(str(file))

    def draft(request: httpx.Request) -> httpx.Response:
        segments = json.loads(request.content)["segments"]
        assert segments == [
            {
                "index": 0,
                "text": 'See <hl id="1">the appendix</hl> for details.',
                "hyperlink_markup": True,
            },
            {"index": 1, "text": "Second paragraph."},
        ]
        return httpx.Response(
            200,
            json={
                "segments": [
                    {"index": 0, "text": 'Подробиці див. в <hl id="1">додатку</hl>.'},
                    {"index": 1, "text": '<hl id="1">Другий</hl> абзац.'},
                ]
            },
        )

    respx_mock.post("https://cloud.example/v1/translate").mock(side_effect=draft)
    polish = respx_mock.post("https://cloud.example/v1/polish").respond(200, json={"repairs": []})
    cloud = CloudAiTranslator("https://cloud.example", "test-token")
    window = file_window(TranslationJob(translator=cloud, request_delay=0))
    history = tmp_path / "history.db"
    window.set_history(history, enabled=True, limit=20)
    window.set_glossary_provider(cloud, 45_000)
    assert not window.editorial_toggle.isVisible()
    window.ai_button.click()
    assert window.editorial_toggle.isVisible() and not window.editorial_toggle.isChecked()
    window.editorial_toggle.setChecked(True)
    _open(window, qtbot, monkeypatch, file)
    assert "<hl" not in window.source_editor.toPlainText()
    window.translate_button.click()
    qtbot.waitUntil(window.save_file_action.isEnabled)
    assert polish.call_count == 1
    source = "See the appendix for details.\n\nSecond paragraph."
    target = "\n\n".join(("Подробиці див. в додатку.", "Другий абзац."))
    assert window.source_editor.toPlainText() == source
    assert window.result_editor.toPlainText() == target
    (entry,) = HistoryStore(history, 20).list()
    assert entry.source_text == source and entry.target_text == target
    assert entry.annotations is not None
    assert entry.annotations.segments[1].source_start == source.index("Second")
    assert entry.annotations.segments[1].target_start == target.index("Другий")
    saved = tmp_path / "translated.docx"
    _save(window, qtbot, monkeypatch, saved)
    translated = Document(str(saved)).paragraphs[0]
    assert translated.text == "Подробиці див. в додатку."
    assert [(link.fragment, link.text) for link in translated.hyperlinks] == [
        ("appendix", "додатку")
    ]
    respx_mock.route(host="127.0.0.1").pass_through()
    sent: list[str] = []

    def capture(texts: list[str], _step: str) -> str:
        sent.extend(texts)
        return "reverse"

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        server.on_request = capture
        window.set_dlx_connection("DLX ready", TranslationJob(translator=dlx, request_delay=0))
        window.dlx_button.click()
        assert not window.editorial_toggle.isVisible()
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled)
    assert sent == ["See", "the appendix", "for details.", "Second paragraph."]
    assert "<hl" not in window.result_editor.toPlainText()
    assert polish.call_count == 1
    _save(window, qtbot, monkeypatch, tmp_path / "dlx-translated.docx")


@pytest.mark.usefixtures("ai_available")
@pytest.mark.parametrize("source_suffix", [".docx", ".pdf"])
def test_gui_word_notes_export_is_opt_in(
    source_suffix: str,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = FIXTURES_DIR / "field_notes.pdf"
    if source_suffix == ".docx":
        source = tmp_path / "source.docx"
        document = Document()
        document.add_heading("Original", level=1)
        document.save(str(source))

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["include_notes"]
        return httpx.Response(
            200,
            json={
                "segments": [
                    {
                        "index": s["index"],
                        "text": s["text"],
                        "notes": [{"kind": "grammar", "text": f"Note {s['index']}"}],
                    }
                    for s in payload["segments"]
                ]
            },
        )

    respx_mock.post("https://cloud.example/v1/translate").mock(side_effect=respond)
    cloud = CloudAiTranslator("https://cloud.example", "test-token")
    window = file_window(TranslationJob(translator=cloud, request_delay=0))
    window.set_glossary_provider(cloud, 45_000)
    window.ai_button.click()
    window.notes_toggle.setChecked(True)
    _open(window, qtbot, monkeypatch, source)
    window.translate_button.click()
    qtbot.waitUntil(window.save_file_action.isEnabled)
    checked: list[bool] = []

    def save_options(options: QMessageBox) -> int:
        checkbox = options.checkBox()
        assert checkbox is not None and not checkbox.isChecked()
        assert checkbox.text() == "Attach philological notes as Word comments"
        checkbox.setChecked(bool(checked))
        checked.append(checkbox.isChecked())
        return int(QMessageBox.StandardButton.Save)

    monkeypatch.setattr(QMessageBox, "exec", save_options)
    plain, annotated = tmp_path / "plain.docx", tmp_path / "annotated.docx"
    _save(window, qtbot, monkeypatch, plain)
    _save(window, qtbot, monkeypatch, annotated)
    assert checked == [False, True]
    with_comments = Document(str(annotated))
    without_comments = Document(str(plain))
    assert [p.text for p in with_comments.paragraphs] == [
        p.text for p in without_comments.paragraphs
    ]
    assert next(comment.text for comment in with_comments.comments) == "Note 0"
    assert not list(without_comments.comments)


def test_docx_reuses_cached_segments_before_pacing_and_preserves_export(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    def write_document(path: Path, second: str) -> None:
        document = Document()
        document.add_heading("Heading", level=1)
        document.add_paragraph(second)
        document.add_paragraph("Closing")
        document.save(str(path))

    source = tmp_path / "source.docx"
    edited = tmp_path / "edited.docx"
    destination = tmp_path / "translated.docx"
    write_document(source, "Original")
    write_document(edited, "Updated")
    now = 100.0
    monkeypatch.setattr(deeplx, "monotonic", lambda: now)

    def advance(seconds: float, cancel: Event) -> bool:
        nonlocal now
        now += seconds
        return not cancel.is_set()

    wait = Mock(side_effect=advance)

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests_sent = Mock(wraps=server.next_step)
        monkeypatch.setattr(server, "next_step", requests_sent)
        job = TranslationJob(
            translator=translator,
            cache=TranslationCache(tmp_path / "cache.db"),
            request_delay=2.5,
            sleep=wait,
            profile=replace(DLX_PROFILE, max_segments=1, max_concurrency=1),
        )
        window = file_window(job)
        _open(window, qtbot, monkeypatch, source)
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled)
        assert requests_sent.call_count == 3
        assert wait.call_count == 2
        _save(window, qtbot, monkeypatch, destination)
        now += 2.5

        _open(window, qtbot, monkeypatch, source)
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled)
        assert requests_sent.call_count == 3
        assert wait.call_count == 2
        _save(window, qtbot, monkeypatch, destination)

        _open(window, qtbot, monkeypatch, edited)
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled)
        assert requests_sent.call_count == 4
        assert wait.call_count == 2
        second_destination = tmp_path / "translated-edited.docx"
        _save(window, qtbot, monkeypatch, second_destination)
        paragraphs = Document(str(second_destination)).paragraphs
        assert [paragraph.text for paragraph in paragraphs] == [
            "[UK] Heading",
            "[UK] Updated",
            "[UK] Closing",
        ]
        assert paragraphs[0].style is not None and paragraphs[0].style.name == "Heading 1"


def test_txt_reuses_paragraphs_after_offsets_and_chunk_limit_change(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = tmp_path / "source.txt"
    output = tmp_path / "translated.txt"
    cache_path = tmp_path / "cache.db"
    long_paragraph = (FIXTURES_DIR / "long_paragraph.txt").read_bytes().decode().strip()
    chunks = split(long_paragraph, 1500)
    assert len(chunks) > 1
    translated_long = join(chunks, [f"[UK] {chunk.text}" for chunk in chunks])
    changed = "An expanded opening shifts every later chunk offset."
    requests: list[str] = []

    def record(texts: list[str], step: str) -> str:
        requests.extend(texts)
        return step

    def write(opening: str) -> None:
        source.write_bytes(f"\r\n  {opening}\r\n\r\n\t{long_paragraph}\n \nClosing\r\n".encode())

    def translate(window: MainWindow, opening: str) -> None:
        _open(window, qtbot, monkeypatch, source)
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled, timeout=5000)
        expected = f"\r\n  [UK] {opening}\r\n\r\n\t{translated_long}\n \n[UK] Closing\r\n"
        assert window.result_editor.toPlainText() == expected.replace("\r\n", "\n")
        _save(window, qtbot, monkeypatch, output)
        assert output.read_bytes() == expected.encode()

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = record
        job = TranslationJob(translator=translator, cache=TranslationCache(cache_path))
        window = file_window(job)
        write("Opening")
        translate(window, "Opening")
        initial = ["Opening", *(chunk.text for chunk in chunks), "Closing"]
        assert requests == initial

        translate(window, "Opening")
        assert requests == initial

        write(changed)
        resized = TranslationJob(
            translator=translator, cache=TranslationCache(cache_path), max_units=750
        )
        translate(file_window(resized), changed)
        assert requests == [*initial, changed]


def test_pdf_reopens_and_translates_only_the_edited_paragraph(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = FIXTURES_DIR / "field_notes.pdf"
    edited = FIXTURES_DIR / "field_notes_edited.pdf"
    output = tmp_path / "translated.docx"
    original = read_pdf(source)
    expected = original.copy()
    expected[4] = "Revised field notes 2"
    assert read_pdf(edited) == expected
    requests: list[str] = []

    def record(texts: list[str], step: str) -> str:
        requests.extend(texts)
        return step

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = record
        window = file_window(
            TranslationJob(translator=translator, cache=TranslationCache(tmp_path / "cache.db"))
        )
        for path, request_count in ((source, 8), (source, 8), (edited, 9)):
            _open(window, qtbot, monkeypatch, path)
            window.translate_button.click()
            qtbot.waitUntil(window.save_file_action.isEnabled, timeout=5000)
            assert len(requests) == request_count
            _save(window, qtbot, monkeypatch, output)

    assert requests == [*dict.fromkeys(original), expected[4]]
    assert [paragraph.text for paragraph in Document(str(output)).paragraphs] == [
        f"[UK] {paragraph}" for paragraph in expected
    ]


@pytest.mark.parametrize("encoding", ["cp1251", "utf-16"])
@pytest.mark.filterwarnings(
    "ignore:Function.*QDragEnterEvent.*marked as deprecated:DeprecationWarning"
)
def test_drop_txt_on_editor_and_save_unicode(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
    encoding: str,
) -> None:
    text = "Сьогодні читаємо українською та перекладаємо цей текст.\r\n\r\n"
    source = tmp_path / "джерело.TXT"
    source.write_bytes(text.encode(encoding))
    destination = tmp_path / "переклад.txt"
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        window = file_window(TranslationJob(translator=translator, request_delay=0))
        target = window.source_editor.viewport()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(source))])
        actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
        enter = QDragEnterEvent(
            QPoint(10, 10),
            actions,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        QApplication.sendEvent(target, enter)
        assert enter.isAccepted()
        drop = QDropEvent(
            QPointF(10, 10),
            actions,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ShiftModifier,
        )
        QApplication.sendEvent(target, drop)
        assert drop.isAccepted()
        assert drop.dropAction() == Qt.DropAction.CopyAction
        qtbot.waitUntil(window.open_file_action.isEnabled)
        assert source.name in window.windowTitle()
        assert window.source_editor.toPlainText() == text.replace("\r\n", "\n")
        assert window.source_editor.isReadOnly()
        assert not window.save_file_action.isEnabled()

        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled)
        _save(window, qtbot, monkeypatch, source)
        assert "keep the original file" in window.statusBar().currentMessage()
        assert source.read_bytes() == text.encode(encoding)
        _save(window, qtbot, monkeypatch, destination.with_suffix(""))
        assert window.statusBar().currentMessage() == "Translation saved."
        assert destination.read_bytes() == f"[UK] {text}".encode()
        window.close_file_action.trigger()
        assert not window.source_editor.isReadOnly()
        assert not window.save_file_action.isEnabled()


@pytest.mark.parametrize("delay", [None, 1.5], ids=["default-delay", "custom-delay"])
def test_twenty_page_docx_through_window(
    delay: float | None,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = tmp_path / "source.docx"
    destination = tmp_path / "result.docx"
    document = Document()
    for index in range(20):
        heading = document.add_heading(f"Chapter {index}", level=1)
        if index:
            heading.paragraph_format.page_break_before = True
        document.add_paragraph(style="List Number").add_run(f"Item {index}").bold = True
        table = document.add_table(rows=1, cols=1, style="Table Grid")
        table.cell(0, 0).text = f"Cell {index}"
    document.sections[0].header.paragraphs[0].text = "Header"
    document.sections[0].footer.paragraphs[0].text = "Footer"
    document.save(str(source))
    waits: list[float] = []
    now = 100.0
    monkeypatch.setattr(deeplx, "monotonic", lambda: now)

    def record_delay(seconds: float, cancel: Event) -> bool:
        nonlocal now
        now += seconds
        waits.append(seconds)
        return not cancel.is_set()

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        job = (
            TranslationJob(translator=translator, sleep=record_delay)
            if delay is None
            else TranslationJob(translator=translator, request_delay=delay, sleep=record_delay)
        )
        window = file_window(job)
        _open(window, qtbot, monkeypatch, source)
        # Exports must still use the package the user opened if the path is replaced later.
        source.write_bytes(b"changed on disk")
        window.translate_button.click()
        assert not window.open_file_action.isEnabled()
        qtbot.waitUntil(window.save_file_action.isEnabled, timeout=10000)
        assert window.progress_bar.value() == window.progress_bar.maximum() == 62
        # Its 62 short segments fit in two requests.
        assert waits == ([] if delay is None else [delay])
        _save(window, qtbot, monkeypatch, destination)

    translated = Document(str(destination))
    assert len(translated.paragraphs) == 40
    assert len(translated.tables) == 20
    for index, table in enumerate(translated.tables):
        heading, item = translated.paragraphs[2 * index : 2 * index + 2]
        assert heading.text == f"[UK] Chapter {index}"
        assert heading.style is not None and heading.style.name == "Heading 1"
        assert bool(heading.paragraph_format.page_break_before) == bool(index)
        assert item.text == f"[UK] Item {index}"
        assert item.style is not None and item.style.name == "List Number"
        assert item.runs[0].bold
        assert table.style is not None and table.style.name == "Table Grid"
        assert table.cell(0, 0).text == f"[UK] Cell {index}"
    assert translated.sections[0].header.paragraphs[0].text == "[UK] Header"
    assert translated.sections[0].footer.paragraphs[0].text == "[UK] Footer"


def test_pdf_exports_and_scanned_file_error_preserves_current_result(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = FIXTURES_DIR / "field_notes.pdf"
    txt = tmp_path / "notes.txt"
    docx = tmp_path / "notes.docx"
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        window = file_window(TranslationJob(translator=translator, request_delay=0))
        _open(window, qtbot, monkeypatch, source)
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled, timeout=5000)
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        _open(window, qtbot, monkeypatch, FIXTURES_DIR / "scanned_field_notes.pdf")
        assert "no extractable text layer" in window.statusBar().currentMessage()
        assert source.name in window.windowTitle()
        _save(window, qtbot, monkeypatch, tmp_path / "missing" / txt.name)
        assert "Could not save" in window.statusBar().currentMessage()
        _save(window, qtbot, monkeypatch, txt)
        _save(window, qtbot, monkeypatch, docx)

    paragraphs = [f"[UK] {paragraph}" for paragraph in read_pdf(source)]
    assert txt.read_bytes() == "\n\n".join(paragraphs).encode()
    assert [paragraph.text for paragraph in Document(str(docx)).paragraphs] == paragraphs


def test_file_failure_dialog_uses_document_progress_and_cancel_preserves_preview(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = tmp_path / "chapters.docx"
    document = Document()
    # The first paragraph fills a request, so the second one is sent alone.
    first = "F" * 1500
    document.add_paragraph(first)
    document.add_paragraph("Second")
    document.save(str(source))
    with (
        fake_dlx(["ok", "401"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        window = file_window(TranslationJob(translator=translator, request_delay=0))
        _open(window, qtbot, monkeypatch, source)
        window.translate_button.click()
        qtbot.waitUntil(lambda: window.findChild(ErrorDialog) is not None)
        dialog = window.findChild(ErrorDialog)
        assert dialog is not None
        assert dialog.heading.text() == "Translation failed in file segment 2 of 2."
        assert window.progress_label.text() == "File translation · Segments completed 1 of 2"
        dialog.cancel_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == f"[UK] {first}"
        assert not window.save_file_action.isEnabled()
        assert window.statusBar().currentMessage() == "Translation cancelled."


def test_cancel_during_retry_preserves_file_preview(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    source = tmp_path / "chapters.docx"
    document = Document()
    # The first paragraph fills a request, so the second one is sent alone.
    first = "F" * 1500
    document.add_paragraph(first)
    document.add_paragraph("Second")
    document.save(str(source))
    requests: list[list[str]] = []

    def record(texts: list[str], step: str) -> str:
        requests.append(texts)
        return step

    with (
        fake_dlx(["ok", "429-retry-after"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        server.on_request = record
        cache = TranslationCache(tmp_path / "cache.db")
        window = file_window(TranslationJob(translator=translator, request_delay=0, cache=cache))
        _open(window, qtbot, monkeypatch, source)
        warning = window.findChild(QLabel, "rate_limit_status")
        assert warning is not None
        window.translate_button.click()
        qtbot.waitUntil(lambda: warning.text() == "Rate limited. Retrying in 9 s.")
        window.cancel_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == f"[UK] {first}"
        assert window.progress_bar.value() == 1
        assert not window.save_file_action.isEnabled()
        assert window.statusBar().currentMessage() == "Translation cancelled."
        assert requests == [[first], ["Second"]]


def test_file_mode_preserves_text_and_confirms_discard(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_bytes(b"First file")
    second.write_bytes(b"Second file")
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        window = file_window(TranslationJob(translator=translator, request_delay=0))
        window.source_editor.setPlainText("Draft")
        window.source_editor.moveCursor(QTextCursor.MoveOperation.End)
        window.source_editor.insertPlainText(" text")
        window.result_editor.setPlainText("Draft translation")
        _open(window, qtbot, monkeypatch, first)
        assert window.source_editor.toPlainText() == "First file"
        window.translate_button.click()
        qtbot.waitUntil(window.save_file_action.isEnabled)

        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
        _open(window, qtbot, monkeypatch, second)
        window.close_file_action.trigger()
        window.translate_button.click()
        assert not window.close()
        assert window.source_editor.toPlainText() == "First file"
        assert window.result_editor.toPlainText() == "[UK] First file"
        assert window.save_file_action.isEnabled()

        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        _open(window, qtbot, monkeypatch, second)
        assert window.source_editor.toPlainText() == "Second file"
        window.close_file_action.trigger()
        assert window.source_editor.toPlainText() == "Draft text"
        assert window.result_editor.toPlainText() == "Draft translation"
        assert window.copy_button.isEnabled()
        window.source_editor.undo()
        assert window.source_editor.toPlainText() == "Draft"


@pytest.mark.usefixtures("ai_available")
def test_inspector_starts_at_the_first_segment_of_a_crlf_file(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_window: Callable[[TranslationJob], MainWindow],
) -> None:
    path = tmp_path / "windows.txt"
    path.write_bytes(b"One\r\n\r\nTwo")
    window = file_window(TranslationJob(translator=Mock()))
    window.ai_button.click()
    _open(window, qtbot, monkeypatch, path)
    segments = tuple(
        SegmentAnnotation(start, start, ("cloud_ai",), (), (PhilologicalNote(NoteKind.IDIOM, "x"),))
        for start in (0, 7)
    )
    annotations = TranslationAnnotations(StylisticRegister.NEUTRAL, segments)
    preview = JobResult("Uno\r\n\r\nDos", None, annotations=annotations)
    window.translation._show_finished(FileJobResult(preview, ("Uno", "Dos")))
    window.files.unsaved = False
    assert window.inspector.isVisible()
    assert window.inspector.toPlainText().startswith("Segment 1")
