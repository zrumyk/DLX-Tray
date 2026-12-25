"""Translate documents through the QML files page and check the exports and the requests."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from docx import Document
from pytestqt.qtbot import QtBot
from tests.conftest import FIXTURES_DIR
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.fakes.pdf_files import make_pdf
from tests.ui.qml_view import choose_file, click, file_result, item

from dlx_tray.core.chunker import join, split
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.profiles import DLX_PROFILE
from dlx_tray.fileio.pdf_io import read_pdf
from dlx_tray.providers import deeplx
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.cache import TranslationCache
from dlx_tray.ui.shell import Shell


@pytest.fixture
def connect(shell: Shell) -> Callable[[TranslationJob], Shell]:
    def set_job(job: TranslationJob) -> Shell:
        shell.set_dlx_connection("DLX ready", job)
        return shell

    return set_job


def _wait(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not shell.is_busy, timeout=10_000)


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def _answer(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")


def _open(shell: Shell, qtbot: QtBot, path: Path, *, discard: bool = False) -> None:
    choose_file(shell, "open_dialog", path)
    if discard:
        _answer(shell, qtbot)
    _wait(shell, qtbot)


def _save(shell: Shell, qtbot: QtBot, path: Path) -> None:
    choose_file(shell, "save_dialog", path)
    # The system dialog has already asked about a name with an extension.
    if shell.question:
        _answer(shell, qtbot)
    _wait(shell, qtbot)
    assert shell.files.unsaved == (not path.exists())


def test_docx_reuses_cached_segments_before_pacing_and_preserves_export(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    connect: Callable[[TranslationJob], Shell],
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
        shell = connect(job)
        _open(shell, qtbot, source)
        click(shell, "file_translate")
        _wait(shell, qtbot)
        assert requests_sent.call_count == 3
        assert wait.call_count == 2
        _save(shell, qtbot, destination)
        now += 2.5

        _open(shell, qtbot, source)
        click(shell, "file_translate")
        _wait(shell, qtbot)
        assert requests_sent.call_count == 3
        assert wait.call_count == 2
        _save(shell, qtbot, destination)

        _open(shell, qtbot, edited)
        click(shell, "file_translate")
        _wait(shell, qtbot)
        assert requests_sent.call_count == 4
        assert wait.call_count == 2
        second_destination = tmp_path / "translated-edited.docx"
        _save(shell, qtbot, second_destination)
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
    connect: Callable[[TranslationJob], Shell],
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

    def translate(shell: Shell, opening: str) -> None:
        _open(shell, qtbot, source)
        click(shell, "file_translate")
        _wait(shell, qtbot)
        expected = f"\r\n  [UK] {opening}\r\n\r\n\t{translated_long}\n \n[UK] Closing\r\n"
        assert file_result(shell) == expected
        _save(shell, qtbot, output)
        assert output.read_bytes() == expected.encode()

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = record
        job = TranslationJob(translator=translator, cache=TranslationCache(cache_path))
        shell = connect(job)
        write("Opening")
        translate(shell, "Opening")
        initial = ["Opening", *(chunk.text for chunk in chunks), "Closing"]
        assert requests == initial

        translate(shell, "Opening")
        assert requests == initial

        write(changed)
        resized = TranslationJob(
            translator=translator, cache=TranslationCache(cache_path), max_units=750
        )
        translate(connect(resized), changed)
        assert requests == [*initial, changed]


def test_pdf_reopens_and_translates_only_the_edited_paragraph(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    connect: Callable[[TranslationJob], Shell],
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
        shell = connect(
            TranslationJob(translator=translator, cache=TranslationCache(tmp_path / "cache.db"))
        )
        for path, request_count in ((source, 8), (source, 8), (edited, 9)):
            _open(shell, qtbot, path)
            click(shell, "file_translate")
            _wait(shell, qtbot)
            assert len(requests) == request_count
            _save(shell, qtbot, output)

    assert requests == [*dict.fromkeys(original), expected[4]]
    assert [paragraph.text for paragraph in Document(str(output)).paragraphs] == [
        f"[UK] {paragraph}" for paragraph in expected
    ]


@pytest.mark.parametrize("delay", [None, 1.5], ids=["default-delay", "custom-delay"])
def test_twenty_page_docx_through_window(
    delay: float | None,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    connect: Callable[[TranslationJob], Shell],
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
        shell = connect(job)
        _open(shell, qtbot, source)
        # Exports must still use the package the user opened if the path is replaced later.
        source.write_bytes(b"changed on disk")
        click(shell, "file_translate")
        assert not item(shell, "open_another").isEnabled()
        _wait(shell, qtbot)
        assert shell.operations.value == shell.operations.maximum == 62
        # Its 62 short segments fit in two requests.
        assert waits == ([] if delay is None else [delay])
        _save(shell, qtbot, destination)

    translated = Document(str(destination))
    assert len(translated.paragraphs) == 40
    assert len(translated.tables) == 20
    for index, table in enumerate(translated.tables):
        heading, point = translated.paragraphs[2 * index : 2 * index + 2]
        assert heading.text == f"[UK] Chapter {index}"
        assert heading.style is not None and heading.style.name == "Heading 1"
        assert bool(heading.paragraph_format.page_break_before) == bool(index)
        assert point.text == f"[UK] Item {index}"
        assert point.style is not None and point.style.name == "List Number"
        assert point.runs[0].bold
        assert table.style is not None and table.style.name == "Table Grid"
        assert table.cell(0, 0).text == f"[UK] Cell {index}"
    assert translated.sections[0].header.paragraphs[0].text == "[UK] Header"
    assert translated.sections[0].footer.paragraphs[0].text == "[UK] Footer"


def test_pdf_exports_and_empty_file_error_preserves_current_result(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    connect: Callable[[TranslationJob], Shell],
) -> None:
    source = FIXTURES_DIR / "field_notes.pdf"
    txt = tmp_path / "notes.txt"
    docx = tmp_path / "notes.docx"
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        shell = connect(TranslationJob(translator=translator, request_delay=0))
        _open(shell, qtbot, source)
        click(shell, "file_translate")
        _wait(shell, qtbot)
        empty = tmp_path / "empty.pdf"
        empty.write_bytes(make_pdf(b""))
        _open(shell, qtbot, empty, discard=True)
        assert "no extractable text layer" in shell.status.text
        assert source.name in shell.window.title()
        _save(shell, qtbot, tmp_path / "missing" / txt.name)
        assert "Could not save" in shell.status.text
        _save(shell, qtbot, txt)
        _save(shell, qtbot, docx)

    paragraphs = [f"[UK] {paragraph}" for paragraph in read_pdf(source)]
    assert txt.read_bytes() == "\n\n".join(paragraphs).encode()
    assert [paragraph.text for paragraph in Document(str(docx)).paragraphs] == paragraphs


def test_file_failure_dialog_uses_document_progress_and_cancel_empties_the_page(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    connect: Callable[[TranslationJob], Shell],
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
        shell = connect(TranslationJob(translator=translator, request_delay=0))
        _open(shell, qtbot, source)
        click(shell, "file_translate")
        qtbot.waitUntil(item(shell, "failure_cancel").hasActiveFocus)
        assert _text(shell, "failure_heading") == "Translation failed in file segment 2 of 2."
        assert shell.operations.text == "File translation · Segments completed 1 of 2"
        click(shell, "failure_cancel")
        _wait(shell, qtbot)
        # The finished part is lost with the drawing, and the cache keeps it.
        assert not file_result(shell) and not item(shell, "save_file").isVisible()
        assert shell.status.text == "Translation cancelled."


def test_cancel_during_retry_sends_nothing_more(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    connect: Callable[[TranslationJob], Shell],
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
        shell = connect(TranslationJob(translator=translator, request_delay=0, cache=cache))
        _open(shell, qtbot, source)
        click(shell, "file_translate")
        qtbot.waitUntil(lambda: _text(shell, "status_text") == "Rate limited. Retrying in 9 s.")
        click(shell, "cancel")
        _wait(shell, qtbot)
        assert not file_result(shell)
        assert shell.operations.value == 1
        assert not item(shell, "save_file").isEnabled()
        assert shell.status.text == "DLX rate limit reached."
        assert shell.status.details.startswith("Translation cancelled.")
        assert requests == [[first], ["Second"]]
