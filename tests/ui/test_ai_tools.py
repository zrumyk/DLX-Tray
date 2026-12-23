"""Use the AI tools of the QML window with a mocked Cloud AI."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from threading import Event

import httpx
import pytest
import respx
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.conftest import FIXTURES_DIR, FakeDLXFactory
from tests.ui.qml_view import choose_file, click, drag, item, press_keys, type_text

from dlx_tray.contracts.cloud_v1 import ExtractedTerm, ExtractTermsResponse
from dlx_tray.core.models import (
    GlossaryEntry,
    Language,
    NoteKind,
    PhilologicalNote,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
)
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text
from dlx_tray.ui.workers import FileJobResult

pytestmark = pytest.mark.usefixtures("ai_available")
_CLOUD_URL = "https://cloud.example"


@pytest.fixture
def cloud(shell: Shell) -> CloudAiTranslator:
    """Turn AI on and connect the shell to the mocked service."""
    cloud = CloudAiTranslator(_CLOUD_URL, "fixture")
    shell.set_dlx_connection("Using Cloud AI", TranslationJob(translator=cloud, request_delay=0))
    shell.set_glossary_provider(cloud, 45_000)
    shell.translation.choose_source("EN")
    click(shell, "nav_ai")
    QTest.qWait(50)
    return cloud


@pytest.fixture
def idle(shell: Shell, qtbot: QtBot) -> Callable[[], None]:
    def wait() -> None:
        QTest.qWait(1)
        qtbot.waitUntil(lambda: shell.glossaries.can_create, timeout=5000)
        QTest.qWait(1)
        qtbot.waitUntil(lambda: shell.glossaries.can_create, timeout=5000)

    return wait


def _translate(request: httpx.Request) -> httpx.Response:
    segments = json.loads(request.content)["segments"]
    return httpx.Response(
        200,
        json={
            "segments": [
                {"index": segment["index"], "text": "Translated " + segment["text"]}
                for segment in segments
            ]
        },
    )


def _open(shell: Shell, idle: Callable[[], None], path: Path) -> None:
    click(shell, "nav_files")
    choose_file(shell, "open_dialog", path)
    idle()


def _save(shell: Shell, idle: Callable[[], None], path: Path) -> None:
    choose_file(shell, "save_dialog", path)
    if shell.question:
        click(shell, "question_accept")
    idle()


def _file_result(shell: Shell) -> str:
    return document_text(shell.files.previews[1])


def _term(source: str, target: str, count: int = 1, **details: str) -> dict[str, object]:
    return {
        "source_term": source,
        "target_term": target,
        "category": "term",
        "count": count,
        **details,
    }


@respx.mock
def test_ai_entry_switches_the_mode_and_its_tools(
    shell: Shell, qtbot: QtBot, cloud: CloudAiTranslator
) -> None:
    entry = item(shell, "nav_ai")
    names = ("ai_register", "ai_glossary", "ai_extract", "ai_notes", "ai_deep", "ai_context")
    assert shell.ai_mode and entry.property("badge") == "On"
    assert all(item(shell, name).isVisible() for name in names)
    assert not item(shell, "ai_extract").isEnabled()
    click(shell, "nav_history")
    assert not item(shell, "ai_register").isVisible()
    click(shell, "nav_files")
    assert item(shell, "ai_register").isVisible()
    with qtbot.waitSignal(shell.mode_changed):
        click(shell, "nav_ai")
    assert not shell.ai_mode and entry.property("badge") == "Off"
    assert not any(item(shell, name).isVisible() for name in names)


@respx.mock
def test_options_reach_the_request_and_notes_follow_the_cursor(
    shell: Shell, qtbot: QtBot, cloud: CloudAiTranslator, tmp_path: Path
) -> None:
    release = Event()

    async def respond(_request: httpx.Request) -> httpx.Response:
        while not release.is_set():
            await asyncio.sleep(0.01)
        notes = [{"kind": "idiom", "text": "Second idiom"}, {"kind": "grammar", "text": "Case"}]
        first = [{"kind": "alternative", "text": "First alternative"}]
        return httpx.Response(
            200,
            json={
                "segments": [
                    {"index": 0, "text": "🎓\r\nFirst", "notes": first},
                    {"index": 1, "text": "Другий", "notes": notes},
                ]
            },
        )

    route = respx.post(f"{_CLOUD_URL}/v1/translate").mock(side_effect=respond)
    history = tmp_path / "history.db"
    shell.set_history(history, enabled=True, limit=10)
    source, result = item(shell, "source_text"), item(shell, "result_text")
    shell.translation.replace_text(shell.translation.source_document, "🌿 First\n\nSecond")
    register = item(shell, "ai_register")
    register.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    assert shell.philology_options.register is StylisticRegister.ACADEMIC
    for name in ("ai_notes", "ai_deep"):
        click(shell, name)
    type_text(shell, "ai_context", "  1800s   narrative ")
    click(shell, "translate")
    try:
        locked = ("ai_notes", "ai_register", "ai_context", "ai_glossary", "ai_extract", "nav_ai")
        assert not any(item(shell, name).isEnabled() for name in locked)
    finally:
        release.set()
    qtbot.waitUntil(lambda: shell.translation.can_translate)
    request = json.loads(route.calls.last.request.content)
    assert request["register"] == "academic" and request["analysis_tier"] == "deep"
    assert request["include_notes"] and request["style_context"] == "1800s narrative"

    panel = item(shell, "notes_text")
    assert panel.isVisible() and "First alternative" in panel.property("text")
    assert "Register: Academic" in panel.property("text")
    assert "Provider: Cloud AI" in panel.property("text")
    source.forceActiveFocus()
    source.setProperty("cursorPosition", source.property("length"))
    assert "Second idiom" in panel.property("text") and "Case" in panel.property("text")
    result.forceActiveFocus()
    result.setProperty("cursorPosition", 1)
    assert "First alternative" in panel.property("text")
    assert "Second idiom" not in panel.property("text")
    # The panel has no width before its first frame.
    qtbot.waitUntil(lambda: panel.width() > 0)
    width = panel.width()
    drag(shell, "notes_divider", -60)
    assert abs(panel.width() - width - 60) <= 1

    click(shell, "ai_inspector")
    assert not panel.isVisible()
    click(shell, "ai_inspector")
    assert panel.isVisible()
    click(shell, "nav_ai")
    assert not panel.isVisible()

    # A history entry keeps its notes without AI.
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: item(shell, "history_list_view").property("count") == 1)
    (entry,) = HistoryStore(history, 10).list()
    shell.history.opened.emit(entry)
    assert not shell.ai_mode and panel.isVisible()
    assert "First alternative" in panel.property("text")


@respx.mock
def test_reviewed_terms_are_used_for_the_text(
    shell: Shell, qtbot: QtBot, cloud: CloudAiTranslator
) -> None:
    respx.post(f"{_CLOUD_URL}/v1/extract-terms").respond(json={"terms": []})
    translation = respx.post(f"{_CLOUD_URL}/v1/translate").mock(side_effect=_translate)
    shell.translation.replace_text(shell.translation.source_document, "Tide")
    click(shell, "ai_extract")
    # The user can look at another page before the answer arrives.
    click(shell, "nav_files")
    qtbot.waitUntil(lambda: shell.term_review is not None)
    QTest.qWait(50)
    assert item(shell, "review_empty").isVisible() and shell.dialog_open
    assert not shell.close_requested()
    click(shell, "add_term")
    press_keys(shell, "tide")
    click(shell, "review_translate")
    assert "nonempty equivalents" in item(shell, "review_error").property("text")
    assert not translation.called
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert shell.term_review is None and not shell.dialog_open

    click(shell, "nav_text")
    click(shell, "ai_extract")
    click(shell, "nav_files")
    qtbot.waitUntil(lambda: shell.term_review is not None)
    QTest.qWait(50)
    item(shell, "review_brief").setProperty("text", "x" * 601)
    click(shell, "review_translate")
    assert "600" in item(shell, "review_error").property("text")
    item(shell, "review_brief").setProperty("text", "  A   sea story ")
    click(shell, "review_translate")
    qtbot.waitUntil(lambda: shell.translation.can_translate)
    assert item(shell, "source_text").isVisible()
    assert item(shell, "result_text").property("text") == "Translated Tide"
    assert json.loads(translation.calls.last.request.content)["document_brief"] == "A sea story"


@pytest.mark.parametrize("suffix", [".docx", ".txt"])
@respx.mock
def test_reviewed_file_snapshot_reaches_pass_two(
    shell: Shell,
    qtbot: QtBot,
    cloud: CloudAiTranslator,
    idle: Callable[[], None],
    tmp_path: Path,
    suffix: str,
) -> None:
    store = GlossaryStore(tmp_path / "glossaries.sqlite3")
    store.save(
        Glossary("Saved terms", Language.EN, Language.UK),
        [
            GlossaryEntry("tide", "saved tide", priority=99),
            GlossaryEntry("harbor", "saved harbor"),
            GlossaryEntry("unmatched", "do not send"),
        ],
    )
    paragraphs = ["Tide and harbor.", "Tide returns.", "Tide returns."]
    paragraphs += [f"Rain falls over Section {index}." for index in range(25)]
    path = tmp_path / ("source" + suffix)
    if suffix == ".docx":
        document = Document()
        for paragraph in paragraphs:
            document.add_paragraph(paragraph)
        document.save(str(path))
    else:
        path.write_text("\n\n".join(paragraphs), encoding="utf-8")
    extraction = respx.post(f"{_CLOUD_URL}/v1/extract-terms").respond(
        json={
            "document_brief": "Original model brief.",
            "terms": [
                _term("Tide", "suggested", 3, pos="noun", note="Maritime sense"),
                _term("harbor", "harbour"),
                _term("tidE", "duplicate"),
            ],
        }
    )
    translation = respx.post(f"{_CLOUD_URL}/v1/translate").mock(side_effect=_translate)
    click(shell, "ai_glossary")
    idle()
    click(shell, "glossary_use")
    _open(shell, idle, path)
    assert item(shell, "ai_glossary").property("hint") == "Saved terms"
    # Both passes must keep using the file we opened.
    path.write_bytes(b"changed after open")
    click(shell, "ai_extract")
    assert not item(shell, "file_translate").isEnabled()
    qtbot.waitUntil(lambda: shell.term_review is not None)
    QTest.qWait(50)

    terms = item(shell, "edit_terms")
    assert terms.property("count") == 2
    model = terms.property("model")
    assert [model.data(model.index(0), role) for role in list(model.roleNames())[:8]] == [
        "Tide",
        "suggested",
        "noun",
        "Maritime sense",
        "0",
        False,
        "term",
        "3",
    ]
    brief = item(shell, "review_brief")
    assert brief.property("text") == "Original model brief."
    brief.setProperty("text", "Mara narrates in the first person. Use ти with Finch.")
    # The keyboard goes from the brief through the editable cells of a row.
    brief.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Tab)
    QTest.keyClick(shell.window, Qt.Key.Key_Tab)
    for text in ("", "reviewed tide", "proper noun", "name given to the current"):
        if text:
            QTest.keyClick(shell.window, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            press_keys(shell, text)
        QTest.keyClick(shell.window, Qt.Key.Key_Tab)
    QTest.keyClick(shell.window, Qt.Key.Key_Tab)
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    click(shell, "remove_terms")
    assert terms.property("count") == 1
    click(shell, "review_translate")
    qtbot.waitUntil(lambda: shell.files.can_save, timeout=5000)
    assert "Translated Tide returns." in _file_result(shell)
    assert json.loads(extraction.calls.last.request.content)["segments"] == list(
        dict.fromkeys(paragraphs)
    )
    blocks = [json.loads(call.request.content) for call in translation.calls]
    assert len(blocks) == 2
    assert {body["document_brief"] for body in blocks} == {
        "Mara narrates in the first person. Use ти with Finch."
    }
    segments = sorted(
        (segment for body in blocks for segment in body["segments"]),
        key=lambda segment: segment["index"],
    )
    assert [segment["text"] for segment in segments] == paragraphs
    glossary = next(body["glossary"] for body in blocks if body["glossary"])
    assert [(term["source_term"], term["target_term"]) for term in glossary] == [
        ("tide", "reviewed tide"),
        ("harbor", "saved harbor"),
    ]
    assert (glossary[0]["pos"], glossary[0]["note"]) == (
        "proper noun",
        "name given to the current",
    )
    saved_id = store.list()[0].id
    assert saved_id is not None
    assert any(entry.target_term == "saved tide" for entry in store.entries(saved_id))


@respx.mock
def test_cancels_an_in_flight_pass_one(
    shell: Shell, qtbot: QtBot, cloud: CloudAiTranslator
) -> None:
    entered = Event()

    async def stalled(_request: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.sleep(30)
        return httpx.Response(200, json={"terms": []})

    respx.post(f"{_CLOUD_URL}/v1/extract-terms").mock(side_effect=stalled)
    translation = respx.post(f"{_CLOUD_URL}/v1/translate")
    shell.translation.replace_text(shell.translation.source_document, "Text for extraction")
    click(shell, "ai_extract")
    qtbot.waitUntil(entered.is_set)
    QTest.qWait(50)
    click(shell, "cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.term_review is None and not translation.called


@respx.mock
def test_reviewed_terms_are_saved_to_glossaries(
    shell: Shell,
    qtbot: QtBot,
    cloud: CloudAiTranslator,
    idle: Callable[[], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = GlossaryStore(tmp_path / "glossaries.sqlite3")
    store.save(Glossary("Other languages", Language.DE, Language.FR), ())
    existing = store.save(
        Glossary("Existing glossary", Language.EN, Language.UK),
        [GlossaryEntry("tide", "previous", priority=99), GlossaryEntry("port", "harbor")],
    )
    assert existing.id is not None
    respx.post(f"{_CLOUD_URL}/v1/extract-terms").respond(
        json={"terms": [_term("Tide", "reviewed", 2)]}
    )
    shell.glossary.use((existing, store.entries(existing.id)))
    shell.translation.replace_text(shell.translation.source_document, "Tide")
    click(shell, "ai_extract")
    qtbot.waitUntil(lambda: shell.term_review is not None)
    QTest.qWait(50)
    click(shell, "review_save")
    idle()
    QTest.qWait(50)
    # Only a glossary for the same languages can take the terms.
    assert item(shell, "terms_glossary").property("displayText") == "Existing glossary"

    def fail(*_args: object) -> None:
        raise OSError

    with monkeypatch.context() as failing:
        failing.setattr(GlossaryStore, "merge", fail)
        click(shell, "terms_merge")
        idle()
    assert "Could not complete" in item(shell, "terms_error").property("text")
    click(shell, "terms_merge")
    idle()
    reviewed = (GlossaryEntry("port", "harbor"), GlossaryEntry("Tide", "reviewed"))
    assert store.entries(existing.id) == reviewed
    assert shell.glossary.active is not None and shell.glossary.active[1] == reviewed
    QTest.qWait(50)
    assert item(shell, "review_translate").isVisible()
    assert not item(shell, "terms_merge").isVisible()

    click(shell, "review_save")
    idle()
    QTest.qWait(50)
    click(shell, "terms_new")
    QTest.qWait(50)
    qtbot.waitUntil(item(shell, "glossary_name").hasActiveFocus)
    press_keys(shell, "new glossary")
    click(shell, "glossary_save")
    idle()
    created = next(glossary for glossary in store.list() if glossary.name == "new glossary")
    assert created.id is not None
    assert store.entries(created.id) == (GlossaryEntry("Tide", "reviewed"),)
    QTest.qWait(50)
    assert item(shell, "review_translate").isVisible()
    click(shell, "review_cancel")
    assert not shell.dialog_open


def test_glossary_button_follows_the_languages(shell: Shell, cloud: CloudAiTranslator) -> None:
    button = item(shell, "ai_glossary")
    shell.translation.choose_source("DE")
    shell.translation.choose_target("EN")
    shell.glossary.use((Glossary("Terms", Language.DE, Language.EN), ()))
    assert button.property("hint") == "Terms"
    click(shell, "swap")
    assert not button.property("hint")
    click(shell, "swap")
    assert button.property("hint") == "Terms"


def test_docx_links_and_the_editorial_check(
    shell: Shell,
    qtbot: QtBot,
    cloud: CloudAiTranslator,
    idle: Callable[[], None],
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    fake_dlx: FakeDLXFactory,
) -> None:
    path = tmp_path / "linked.docx"
    document = Document()
    paragraph = document.add_paragraph("See ")
    link = OxmlElement("w:hyperlink")
    link.set(qn("w:anchor"), "appendix")
    link.add_r().text = "the appendix"
    paragraph._p.append(link)
    paragraph.add_run(" for details.")
    document.add_paragraph("Second paragraph.")
    document.save(str(path))
    draft = respx_mock.post(f"{_CLOUD_URL}/v1/translate").respond(
        json={
            "segments": [
                {"index": 0, "text": 'Подробиці див. в <hl id="1">додатку</hl>.'},
                {"index": 1, "text": '<hl id="1">Другий</hl> абзац.'},
            ]
        }
    )
    polish = respx_mock.post(f"{_CLOUD_URL}/v1/polish").respond(json={"repairs": []})
    history = tmp_path / "history.db"
    shell.set_history(history, enabled=True, limit=20)
    editorial = item(shell, "ai_editorial")
    assert editorial.isVisible() and not editorial.property("checked")
    click(shell, "ai_editorial")
    _open(shell, idle, path)
    source_document = shell.files.previews[0]
    assert "<hl" not in document_text(source_document)
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: shell.files.can_save)
    assert json.loads(draft.calls.last.request.content)["segments"] == [
        {
            "index": 0,
            "text": 'See <hl id="1">the appendix</hl> for details.',
            "hyperlink_markup": True,
        },
        {"index": 1, "text": "Second paragraph."},
    ]
    assert polish.call_count == 1
    source = "See the appendix for details.\n\nSecond paragraph."
    target = "\n\n".join(("Подробиці див. в додатку.", "Другий абзац."))
    assert document_text(source_document) == source and _file_result(shell) == target
    (entry,) = HistoryStore(history, 20).list()
    assert (entry.source_text, entry.target_text) == (source, target)
    assert entry.annotations is not None
    assert entry.annotations.segments[1].source_start == source.index("Second")
    assert entry.annotations.segments[1].target_start == target.index("Другий")
    saved = tmp_path / "translated.docx"
    _save(shell, idle, saved)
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
        click(shell, "nav_ai")
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=dlx, request_delay=0))
        assert not item(shell, "ai_editorial").isVisible()
        click(shell, "file_translate")
        qtbot.waitUntil(lambda: shell.files.can_save and shell.files.unsaved)
    assert sent == ["See", "the appendix", "for details.", "Second paragraph."]
    assert "<hl" not in _file_result(shell) and polish.call_count == 1
    _save(shell, idle, tmp_path / "dlx.docx")
    translated = Document(str(tmp_path / "dlx.docx")).paragraphs[0]
    assert [link.fragment for link in translated.hyperlinks] == ["appendix"]


@pytest.mark.parametrize("source_suffix", [".docx", ".pdf"])
@respx.mock
def test_word_notes_export_is_opt_in(
    shell: Shell,
    qtbot: QtBot,
    cloud: CloudAiTranslator,
    idle: Callable[[], None],
    tmp_path: Path,
    source_suffix: str,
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
        segments = [
            {
                "index": segment["index"],
                "text": segment["text"],
                "notes": [{"kind": "grammar", "text": f"Note {segment['index']}"}],
            }
            for segment in payload["segments"]
        ]
        return httpx.Response(200, json={"segments": segments})

    respx.post(f"{_CLOUD_URL}/v1/translate").mock(side_effect=respond)
    click(shell, "ai_notes")
    _open(shell, idle, source)
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: shell.files.can_save, timeout=5000)
    assert item(shell, "file_notes_text").isVisible()
    plain, annotated = tmp_path / "plain.docx", tmp_path / "annotated.docx"
    for path in (plain, annotated):
        choose_file(shell, "save_dialog", path)
        QTest.qWait(50)
        option = item(shell, "question_option")
        assert option.isVisible() and not option.property("checked")
        if path is annotated:
            click(shell, "question_option")
        click(shell, "question_accept")
        idle()
    with_comments, without_comments = Document(str(annotated)), Document(str(plain))
    assert [p.text for p in with_comments.paragraphs] == [
        p.text for p in without_comments.paragraphs
    ]
    assert next(comment.text for comment in with_comments.comments) == "Note 0"
    assert not list(without_comments.comments)


def test_file_notes_start_at_the_first_segment_and_stay_with_the_file(
    shell: Shell, cloud: CloudAiTranslator, idle: Callable[[], None], tmp_path: Path
) -> None:
    path = tmp_path / "windows.txt"
    path.write_bytes(b"One\r\n\r\nTwo")
    _open(shell, idle, path)
    segments = tuple(
        SegmentAnnotation(start, start, ("cloud_ai",), (), (PhilologicalNote(NoteKind.IDIOM, "x"),))
        for start in (0, 7)
    )
    annotations = TranslationAnnotations(StylisticRegister.NEUTRAL, segments)
    preview = JobResult("Uno\r\n\r\nDos", None, annotations=annotations)
    shell.translation._show_finished(FileJobResult(preview, ("Uno", "Dos")))
    panel = item(shell, "file_notes_text")
    assert panel.isVisible() and panel.property("text").startswith("Segment 1")
    source = item(shell, "file_source_text")
    source.forceActiveFocus()
    source.setProperty("cursorPosition", source.property("length"))
    assert panel.property("text").startswith("Segment 2")
    click(shell, "nav_text")
    assert not item(shell, "notes_text").isVisible()
    shell.translation.replace_text(shell.translation.source_document, "Draft")
    click(shell, "nav_files")
    assert panel.property("text").startswith("Segment 2")
    shell.files.unsaved = False
    shell.close_file()
    assert not panel.property("text")


def test_selection_opens_on_the_text_page_and_waits(
    shell: Shell, idle: Callable[[], None], tmp_path: Path
) -> None:
    path = tmp_path / "file.txt"
    path.write_text("File text", encoding="utf-8")
    _open(shell, idle, path)
    shell.open_selection_in_ai("Selected text")
    assert shell.ai_mode and shell.philology_options.include_notes and not shell.is_busy
    assert item(shell, "source_text").isVisible()
    assert item(shell, "source_text").property("text") == "Selected text"
    assert item(shell, "result_text").property("text") == ""
    # The file stays open on its own page.
    click(shell, "nav_files")
    assert item(shell, "file_source_text").property("text") == "File text"


@pytest.mark.parametrize("action", ["translate", "ai_extract"])
def test_unconfigured_ai_opens_the_cloud_settings(shell: Shell, action: str) -> None:
    click(shell, "nav_ai")
    shell.set_dlx_connection("Add a server URL", None, requires_settings=True)
    shell.translation.replace_text(shell.translation.source_document, "Do not send this")
    QTest.qWait(50)
    click(shell, action)
    assert item(shell, "cloud_token").hasActiveFocus() and shell.ai_mode


def _notes() -> TranslationAnnotations:
    note = PhilologicalNote(NoteKind.IDIOM, "A long explanation. " * 20)
    segment = SegmentAnnotation(0, 0, ("cloud_ai",), (), (note,))
    return TranslationAnnotations(StylisticRegister.NEUTRAL, (segment,))


def test_texts_stay_usable_in_the_smallest_window(
    shell: Shell, cloud: CloudAiTranslator, idle: Callable[[], None], tmp_path: Path, qtbot: QtBot
) -> None:
    window = shell.window
    window.resize(window.minimumWidth(), window.minimumHeight())
    path = tmp_path / "file.txt"
    path.write_text("One", encoding="utf-8")
    view = item(shell, "page_view")
    for prefix in ("", "file_"):
        if prefix:
            _open(shell, idle, path)
            preview = JobResult("Uno", None, annotations=_notes())
            shell.translation._show_finished(FileJobResult(preview, ("Uno",)))
            shell.files.unsaved = False
        else:
            shell.translation.replace_text(shell.translation.source_document, "One")
            shell.translation._show_finished(JobResult("Uno", None, annotations=_notes()))
        QTest.qWait(100)
        assert item(shell, prefix + "notes_text").isVisible()
        assert item(shell, prefix + "source_pane").height() >= 100
        # The keyboard brings every part into view.
        for name in ("translate", "source_text", "notes_text"):
            view.setProperty("contentY", 0)
            target = item(shell, prefix + name)
            window.requestActivate()
            item(shell, "nav_text").forceActiveFocus()
            target.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            top = target.mapToItem(view, QPointF(0, 0)).y()
            assert -1 <= top < view.height() - 20, name
    click(shell, "nav_history")
    assert view.property("contentY") == 0
    assert view.property("contentHeight") == view.height()


def _review(shell: Shell) -> None:
    response = ExtractTermsResponse(
        document_brief="Brief.",
        terms=[ExtractedTerm(source_term="tide", target_term="приплив", category="term", count=1)],
    )
    content = shell.files.file or "Tide"
    shell.glossary.terms_extracted.emit((content, Language.EN, Language.UK), response)
    QTest.qWait(50)


def test_reviewed_terms_survive_a_declined_question(
    shell: Shell, cloud: CloudAiTranslator, idle: Callable[[], None], tmp_path: Path, qtbot: QtBot
) -> None:
    path = tmp_path / "file.txt"
    path.write_text("Tide", encoding="utf-8")
    _open(shell, idle, path)
    preview = JobResult("Приплив", None)
    shell.translation._show_finished(FileJobResult(preview, ("Приплив",)))
    assert shell.files.unsaved
    _review(shell)
    item(shell, "review_brief").setProperty("text", "Edited brief.")
    click(shell, "review_translate")
    QTest.qWait(50)
    click(shell, "question_cancel")
    QTest.qWait(50)
    assert shell.term_review is not None and item(shell, "review_translate").isVisible()
    assert item(shell, "review_brief").property("text") == "Edited brief."
    assert item(shell, "edit_terms").property("count") == 1
    with respx.mock:
        route = respx.post(f"{_CLOUD_URL}/v1/translate").mock(side_effect=_translate)
        click(shell, "review_translate")
        QTest.qWait(50)
        click(shell, "question_accept")
        assert shell.term_review is None
        qtbot.waitUntil(lambda: shell.files.can_save, timeout=5000)
    assert json.loads(route.calls.last.request.content)["document_brief"] == "Edited brief."


def test_a_review_waits_for_an_open_question(shell: Shell, cloud: CloudAiTranslator) -> None:
    answers: list[bool] = []
    shell._ask("Discard changes?", "Discard them?", "Discard", lambda yes, _: answers.append(yes))
    _review(shell)
    assert shell.term_review is None
    click(shell, "question_cancel")
    assert answers == [False] and shell.term_review is not None


@respx.mock
def test_closing_during_an_extraction_shows_no_review(
    shell: Shell, qtbot: QtBot, cloud: CloudAiTranslator
) -> None:
    release = Event()

    def respond(_request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return httpx.Response(200, json={"document_brief": "Brief.", "terms": []})

    respx.post(f"{_CLOUD_URL}/v1/extract-terms").mock(side_effect=respond)
    shell.translation.replace_text(shell.translation.source_document, "Tide")
    click(shell, "ai_extract")
    with qtbot.waitSignal(shell.closed):
        shell.window.close()
        release.set()
    assert shell.term_review is None
