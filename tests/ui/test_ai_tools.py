"""Use the AI tools of the QML window with a mocked Gemini."""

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
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.conftest import FIXTURES_DIR, FakeDLXFactory
from tests.fakes.fake_gemini import (
    gemini_answer,
    gemini_client,
    gemini_input,
    gemini_route,
    translate_all,
)
from tests.ui.qml_view import (
    choose_file,
    click,
    click_more,
    drag,
    file_result,
    item,
    list_item,
    press_keys,
    type_text,
    use_ai,
)

from dlx_tray.config import UiLanguage
from dlx_tray.contracts.ai_models import ExtractedTerm, ExtractTermsResponse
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
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.gemini import GeminiTranslator
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import FileJobResult


@pytest.fixture
def cloud(shell: Shell, tmp_path: Path) -> GeminiTranslator:
    """Turn AI on and connect the shell to the mocked service."""
    cloud = gemini_client(tmp_path, paid="fixture")
    shell.set_dlx_connection("AI is ready", TranslationJob(translator=cloud, request_delay=0))
    shell.set_glossary_provider(cloud, 45_000)
    shell.translation.choose_source("EN")
    # Text and Files have a switch of their own.
    shell.window.setProperty("page", 1)
    use_ai(shell)
    shell.window.setProperty("page", 0)
    use_ai(shell)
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


def _open(shell: Shell, idle: Callable[[], None], path: Path) -> None:
    click(shell, "nav_files")
    choose_file(shell, "open_dialog", path)
    idle()


def _save(shell: Shell, idle: Callable[[], None], path: Path) -> None:
    choose_file(shell, "save_dialog", path)
    if shell.question:
        click(shell, "question_accept")
    idle()


def _term(source: str, target: str, count: int = 1, **details: str) -> dict[str, object]:
    return {
        "source_term": source,
        "target_term": target,
        "category": "term",
        "count": count,
        **details,
    }


def test_every_page_has_its_own_switch_and_choices(shell: Shell, qtbot: QtBot) -> None:
    window = shell.window
    names = ("ai_register", "ai_notes", "ai_more")
    assert item(shell, "ai_off").property("checked") and not shell.ai_mode
    assert not any(item(shell, name).isVisible() for name in names)
    width = item(shell, "nav_text").property("fullWidth")
    with qtbot.waitSignal(shell.mode_changed):
        use_ai(shell)
    assert shell.ai_mode and all(item(shell, name).isVisible() for name in names)
    assert list_item(shell, "nav_text", "ai_sign").isVisible()
    QTest.qWait(30)
    assert item(shell, "nav_text").property("fullWidth") == width + 28
    shell.tools.choose_register("academic")
    shell.tools.set_style_context("Old letters")
    with qtbot.waitSignal(shell.mode_changed):
        click(shell, "nav_files")
    assert not shell.ai_mode and not item(shell, "ai_register").isVisible()
    use_ai(shell)
    assert item(shell, "ai_register").property("code") == "neutral"
    click(shell, "ai_more")
    QTest.qWait(30)
    assert item(shell, "ai_context").property("text") == ""
    QTest.keyClick(window, Qt.Key.Key_Escape)
    click(shell, "nav_history")
    assert not item(shell, "ai_switch").isVisible()
    # The page before is still the one that counts for the connection.
    assert shell.ai_mode
    click(shell, "nav_text")
    assert item(shell, "ai_register").property("code") == "academic"
    click(shell, "ai_more")
    QTest.qWait(30)
    assert item(shell, "ai_context").property("text") == "Old letters"
    QTest.keyClick(window, Qt.Key.Key_Escape)
    use_ai(shell, False)
    assert shell.uses_ai("files") and not shell.uses_ai("text")
    assert not list_item(shell, "nav_text", "ai_sign").isVisible()


def test_another_page_closes_the_open_choices(shell: Shell) -> None:
    use_ai(shell)
    shell.tools.set_style_context("Old letters")
    click(shell, "ai_more")
    QTest.qWait(30)
    panel = item(shell, "ai_more_panel_content")
    assert panel.isVisible()
    # A dropped file opens its page under the panel.
    shell.window.setProperty("page", 1)
    QTest.qWait(30)
    assert not panel.isVisible() and shell.tools.style_context == ""


@pytest.mark.parametrize("language", ["en", "uk"])
@respx.mock
def test_the_smallest_window_shows_the_buttons_that_translate(
    qapp: QApplication,
    shell: Shell,
    cloud: GeminiTranslator,
    idle: Callable[[], None],
    tmp_path: Path,
    language: UiLanguage,
) -> None:
    window = shell.window
    window.resize(window.minimumWidth(), window.minimumHeight())
    path = tmp_path / "file.docx"
    document = Document()
    document.add_paragraph("One")
    document.save(str(path))
    with interface_language(qapp, language):
        shell._engine.retranslate()
        shell.tools.choose_register("official")
        shell.translation.replace_text(shell.translation.source_document, "One")
        for name in ("translate", "file_translate"):
            if name == "file_translate":
                _open(shell, idle, path)
            QTest.qWait(100)
            view = item(shell, "page_view")
            assert (
                view.property("contentY") == 0 and view.property("contentHeight") <= view.height()
            )
            button = item(shell, name)
            bottom = button.mapToItem(view, QPointF(0, button.height())).y()
            assert button.isEnabled() and bottom <= view.height(), name
            more = item(shell, "ai_more")
            assert more.mapToItem(view, QPointF(more.width(), 0)).x() <= view.width() + 1
    shell.window.setProperty("page", 0)


def test_the_switch_follows_the_keyboard(shell: Shell) -> None:
    window = shell.window
    item(shell, "ai_off").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(window, Qt.Key.Key_Right)
    assert shell.ai_mode and item(shell, "ai_on").hasActiveFocus()
    QTest.keyClick(window, Qt.Key.Key_Left)
    assert not shell.ai_mode and item(shell, "ai_off").hasActiveFocus()
    # Images wait for their release.
    click(shell, "nav_images")
    assert item(shell, "ai_on").property("text") == "AI · soon"
    assert not item(shell, "ai_on").isEnabled() and item(shell, "ai_off").property("checked")
    item(shell, "ai_off").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(window, Qt.Key.Key_Right)
    assert not shell.uses_ai("images") and item(shell, "ai_off").hasActiveFocus()
    shell.tools.set_ai_mode(True)
    assert not shell.uses_ai("images")


@respx.mock
def test_options_reach_the_request_and_notes_follow_the_cursor(
    shell: Shell, qtbot: QtBot, cloud: GeminiTranslator, tmp_path: Path
) -> None:
    release = Event()

    async def respond(_request: httpx.Request) -> httpx.Response:
        while not release.is_set():
            await asyncio.sleep(0.01)
        notes = [{"kind": "idiom", "text": "Second idiom"}, {"kind": "grammar", "text": "Case"}]
        first = [{"kind": "alternative", "text": "First alternative"}]
        return gemini_answer(
            {
                "segments": [
                    {"index": 0, "text": "🎓\r\nFirst", "notes": first},
                    {"index": 1, "text": "Другий", "notes": notes},
                ]
            }
        )

    route = gemini_route(respx, "translate").mock(side_effect=respond)
    history = tmp_path / "history.db"
    shell.set_history(history, enabled=True, limit=10)
    source, result = item(shell, "source_text"), item(shell, "result_text")
    shell.translation.replace_text(shell.translation.source_document, "🌿 First\n\nSecond")
    register = item(shell, "ai_register")
    register.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    assert shell.page_options["text"].register is StylisticRegister.ACADEMIC
    click(shell, "ai_notes")
    click_more(shell, "ai_deep")
    type_text(shell, "ai_context", "  1800s   narrative ")
    assert item(shell, "ai_more").property("text") == "More: 2"
    click(shell, "translate")
    try:
        locked = ("ai_notes", "ai_register", "ai_context", "ai_extract", "ai_off", "ai_on")
        assert not any(item(shell, name).isEnabled() for name in locked)
    finally:
        release.set()
    qtbot.waitUntil(lambda: shell.translation.can_translate)
    request = gemini_input(route)
    assert request["register"] == "academic"
    config = json.loads(route.calls.last.request.content)["generation_config"]
    assert config["thinking_level"] == "medium"
    assert request["include_notes"] and request["style_context"] == "1800s narrative"

    panel = item(shell, "notes_list")
    texts = [row["text"] for row in shell.notes.notes]
    assert panel.isVisible() and texts == ["First alternative", "Second idiom", "Case"]
    assert [row["kind"] for row in shell.notes.notes] == ["Alternative", "Idiom", "Grammar"]
    source.forceActiveFocus()
    source.setProperty("cursorPosition", source.property("length"))
    assert shell.notes.chosen == 1
    result.forceActiveFocus()
    result.setProperty("cursorPosition", 1)
    assert shell.notes.chosen == 0
    # The panel has no width before its first frame.
    qtbot.waitUntil(lambda: panel.width() > 0)
    width = panel.width()
    drag(shell, "notes_divider", -60)
    assert abs(panel.width() - width - 60) <= 1

    click(shell, "ai_notes")
    assert not panel.isVisible()
    click(shell, "ai_notes")
    assert panel.isVisible()
    use_ai(shell, False)
    assert not panel.isVisible()

    # A history entry keeps its notes without AI.
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: item(shell, "history_list_view").property("count") == 1)
    (entry,) = HistoryStore(history, 10).list()
    shell.history.opened.emit(entry)
    assert not shell.ai_mode and panel.isVisible()
    assert [row["text"] for row in shell.notes.notes] == texts


@respx.mock
def test_reviewed_terms_are_used_for_the_text(
    shell: Shell, qtbot: QtBot, cloud: GeminiTranslator
) -> None:
    gemini_route(respx, "extract").mock(
        return_value=gemini_answer({"document_brief": "", "terms": []})
    )
    translation = gemini_route(respx, "translate").mock(side_effect=translate_all)
    shell.translation.replace_text(shell.translation.source_document, "Tide")
    click_more(shell, "ai_extract")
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
    click_more(shell, "ai_extract")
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
    assert gemini_input(translation)["document_brief"] == "A sea story"


@pytest.mark.parametrize("suffix", [".docx", ".txt"])
@respx.mock
def test_reviewed_file_snapshot_reaches_pass_two(
    shell: Shell,
    qtbot: QtBot,
    cloud: GeminiTranslator,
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
    extraction = gemini_route(respx, "extract").mock(
        return_value=gemini_answer(
            {
                "document_brief": "Original model brief.",
                "terms": [
                    _term("Tide", "suggested", 3, pos="noun", note="Maritime sense"),
                    _term("harbor", "harbour"),
                    _term("tidE", "duplicate"),
                ],
            }
        )
    )
    translation = gemini_route(respx, "translate").mock(side_effect=translate_all)
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_use")
    _open(shell, idle, path)
    assert shell.panel.label == "Saved terms"
    # Both passes must keep using the file we opened.
    path.write_bytes(b"changed after open")
    click_more(shell, "ai_extract")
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
    assert "Translated Tide returns." in file_result(shell)
    assert gemini_input(extraction)["segments"] == list(dict.fromkeys(paragraphs))
    blocks = [gemini_input(call.request) for call in translation.calls]
    assert len(blocks) == 2
    assert {body["document_brief"] for body in blocks} == {
        "Mara narrates in the first person. Use ти with Finch."
    }
    segments = sorted(
        (segment for body in blocks for segment in body["segments"]),
        key=lambda segment: segment["index"],
    )
    assert [segment["text"] for segment in segments] == paragraphs
    # Every segment brings only its own terms.
    tide = {
        "source": "tide",
        "target": "reviewed tide",
        "pos": "proper noun",
        "note": "name given to the current",
    }
    harbor = {"source": "harbor", "target": "saved harbor"}
    assert [segment["glossary"] for segment in segments[:4]] == [[harbor, tide], [tide], [tide], []]
    saved_id = store.list()[0].id
    assert saved_id is not None
    assert any(entry.target_term == "saved tide" for entry in store.entries(saved_id))


@respx.mock
def test_cancels_an_in_flight_pass_one(shell: Shell, qtbot: QtBot, cloud: GeminiTranslator) -> None:
    entered = Event()

    async def stalled(_request: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.sleep(30)
        return gemini_answer({"document_brief": "", "terms": []})

    gemini_route(respx, "extract").mock(side_effect=stalled)
    translation = gemini_route(respx, "translate")
    shell.translation.replace_text(shell.translation.source_document, "Text for extraction")
    click_more(shell, "ai_extract")
    qtbot.waitUntil(entered.is_set)
    QTest.qWait(50)
    click(shell, "cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.term_review is None and not translation.called


@respx.mock
def test_reviewed_terms_are_saved_to_glossaries(
    shell: Shell,
    qtbot: QtBot,
    cloud: GeminiTranslator,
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
    gemini_route(respx, "extract").mock(
        return_value=gemini_answer({"document_brief": "", "terms": [_term("Tide", "reviewed", 2)]})
    )
    shell.glossary.use((existing, store.entries(existing.id)))
    shell.translation.replace_text(shell.translation.source_document, "Tide")
    click_more(shell, "ai_extract")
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
    assert shell.glossary.terms(Language.EN, Language.UK) == reviewed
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


def test_glossary_button_follows_the_languages(shell: Shell, cloud: GeminiTranslator) -> None:
    panel = shell.panel
    shell.translation.choose_source("DE")
    shell.translation.choose_target("EN")
    entries = (GlossaryEntry("Flut", "tide"),)
    shell.glossary.use((Glossary("Terms", Language.DE, Language.EN, id=1), entries))
    assert (panel.label, panel.state) == ("Terms", "on") and panel.inserts
    assert panel.explanation == "AI uses these terms in the right form."
    click(shell, "swap")
    assert (panel.label, panel.state) == ("Glossary", "none") and not panel.inserts
    # DLX could find the language of the text, but AI needs the pair.
    shell.translation.choose_source(Language.AUTO.value)
    shell.translation.choose_target("EN")
    assert panel.state == "none"
    assert panel.explanation == "To give AI these terms, choose the language of the text."
    use_ai(shell, False)
    assert panel.label == "Terms" and panel.state != "none"


def test_docx_links_and_the_editorial_check(
    shell: Shell,
    qtbot: QtBot,
    cloud: GeminiTranslator,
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
    draft = gemini_route(respx_mock, "translate").mock(
        return_value=gemini_answer(
            {
                "segments": [
                    {"index": 0, "text": 'Подробиці див. в <hl id="1">додатку</hl>.'},
                    {"index": 1, "text": '<hl id="1">Другий</hl> абзац.'},
                ]
            }
        )
    )
    polish = gemini_route(respx_mock, "polish").mock(return_value=gemini_answer({"repairs": []}))
    history = tmp_path / "history.db"
    shell.set_history(history, enabled=True, limit=20)
    _open(shell, idle, path)
    click_more(shell, "ai_editorial")
    assert shell.tools.editorial_check and not shell.page_options["text"].editorial_check
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: shell.files.can_save)
    assert gemini_input(draft)["segments"] == [
        {
            "index": 0,
            "text": 'See <hl id="1">the appendix</hl> for details.',
            "hyperlink_markup": True,
            "glossary": [],
        },
        {"index": 1, "text": "Second paragraph.", "glossary": []},
    ]
    assert polish.call_count == 1
    source = "See the appendix for details.\n\nSecond paragraph."
    target = "\n\n".join(("Подробиці див. в додатку.", "Другий абзац."))
    assert file_result(shell) == target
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
        use_ai(shell, False)
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=dlx, request_delay=0))
        assert not item(shell, "ai_more").isVisible()
        click(shell, "file_translate")
        qtbot.waitUntil(lambda: shell.files.can_save and shell.files.unsaved)
    assert sent == ["See", "the appendix", "for details.", "Second paragraph."]
    assert "<hl" not in file_result(shell) and polish.call_count == 1
    _save(shell, idle, tmp_path / "dlx.docx")
    translated = Document(str(tmp_path / "dlx.docx")).paragraphs[0]
    assert [link.fragment for link in translated.hyperlinks] == ["appendix"]


@pytest.mark.parametrize("source_suffix", [".docx", ".pdf"])
@respx.mock
def test_word_notes_export_is_opt_in(
    shell: Shell,
    qtbot: QtBot,
    cloud: GeminiTranslator,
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
        payload = gemini_input(request)
        assert payload["include_notes"]
        segments = [
            {
                "index": segment["index"],
                "text": segment["text"],
                "notes": [{"kind": "grammar", "text": f"Note {segment['index']}"}],
            }
            for segment in payload["segments"]
        ]
        return gemini_answer({"segments": segments})

    gemini_route(respx, "translate").mock(side_effect=respond)
    _open(shell, idle, source)
    click(shell, "ai_notes")
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: shell.files.can_save, timeout=5000)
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


def test_selection_opens_on_the_text_page_and_waits(
    shell: Shell, idle: Callable[[], None], tmp_path: Path
) -> None:
    path = tmp_path / "file.txt"
    path.write_text("File text", encoding="utf-8")
    _open(shell, idle, path)
    shell.open_selection_in_ai("Selected text")
    # Notes cost more, so nobody turns them on but the user.
    assert shell.uses_ai("text") and not shell.uses_ai("files")
    assert not shell.page_options["text"].include_notes and not shell.is_busy
    assert item(shell, "source_text").isVisible()
    assert item(shell, "source_text").property("text") == "Selected text"
    assert item(shell, "result_text").property("text") == ""
    # The file stays open on its own page.
    click(shell, "nav_files")
    assert item(shell, "file_name").property("text") == "file.txt"


@pytest.mark.parametrize("action", ["translate", "ai_extract"])
def test_unconfigured_ai_opens_the_ai_settings(shell: Shell, action: str) -> None:
    use_ai(shell)
    shell.set_dlx_connection("Add a key", None, requires_settings=True)
    shell.translation.replace_text(shell.translation.source_document, "Do not send this")
    QTest.qWait(50)
    (click if action == "translate" else click_more)(shell, action)
    assert item(shell, "gemini_free_key").hasActiveFocus() and shell.ai_mode


def _notes() -> TranslationAnnotations:
    note = PhilologicalNote(NoteKind.IDIOM, "A long explanation. " * 20)
    segment = SegmentAnnotation(0, 0, ("cloud_ai",), (), (note,))
    return TranslationAnnotations(StylisticRegister.NEUTRAL, (segment,))


def test_texts_stay_usable_in_the_smallest_window(
    shell: Shell, cloud: GeminiTranslator, idle: Callable[[], None], tmp_path: Path, qtbot: QtBot
) -> None:
    window = shell.window
    window.resize(window.minimumWidth(), window.minimumHeight())
    path = tmp_path / "file.txt"
    path.write_text("One", encoding="utf-8")
    click(shell, "ai_notes")
    view = item(shell, "page_view")
    for in_file in (False, True):
        if in_file:
            _open(shell, idle, path)
            shell.translation._show_finished(FileJobResult(JobResult("Uno", None), ("Uno",)))
            shell.files.unsaved = False
            names = ("file_translate", "save_file", "source_languages")
        else:
            shell.translation.replace_text(shell.translation.source_document, "One")
            shell.translation._show_finished(JobResult("Uno", None, annotations=_notes()))
            names = ("translate", "source_text", "notes_list")
        QTest.qWait(100)
        if not in_file:
            assert item(shell, "notes_list").isVisible()
            assert item(shell, "source_pane").height() >= 100
            # The notes below fit too.
            assert view.property("contentHeight") <= view.height()
        # The keyboard brings every part into view.
        for name in names:
            view.setProperty("contentY", 0)
            target = item(shell, name)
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
    shell: Shell, cloud: GeminiTranslator, idle: Callable[[], None], tmp_path: Path, qtbot: QtBot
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
        route = gemini_route(respx, "translate").mock(side_effect=translate_all)
        click(shell, "review_translate")
        QTest.qWait(50)
        click(shell, "question_accept")
        assert shell.term_review is None
        qtbot.waitUntil(lambda: shell.files.can_save, timeout=5000)
    assert gemini_input(route)["document_brief"] == "Edited brief."


def test_a_review_waits_for_an_open_question(shell: Shell, cloud: GeminiTranslator) -> None:
    answers: list[bool] = []
    shell._ask("Discard changes?", "Discard them?", "Discard", lambda yes, _: answers.append(yes))
    _review(shell)
    assert shell.term_review is None
    click(shell, "question_cancel")
    assert answers == [False] and shell.term_review is not None


@respx.mock
def test_closing_during_an_extraction_shows_no_review(
    shell: Shell, qtbot: QtBot, cloud: GeminiTranslator
) -> None:
    release = Event()

    def respond(_request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return gemini_answer({"document_brief": "Brief.", "terms": []})

    gemini_route(respx, "extract").mock(side_effect=respond)
    shell.translation.replace_text(shell.translation.source_document, "Tide")
    click_more(shell, "ai_extract")
    with qtbot.waitSignal(shell.closed):
        shell.window.close()
        release.set()
    assert shell.term_review is None
