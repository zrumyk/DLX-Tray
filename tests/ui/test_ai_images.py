"""AI on the Images page. It is complete, but switched off until its constant changes."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Event

import httpx
import pytest
import respx
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.core.test_pipeline import FakeTranslator
from tests.fakes.fake_gemini import (
    gemini_answer,
    gemini_client,
    gemini_input,
    gemini_route,
)
from tests.ui.qml_view import click, click_item, item, list_item, open_page, use_ai
from tests.ui.test_image_translation import picture, recognition

from dlx_tray import config
from dlx_tray.core.models import (
    AnalysisTier,
    GlossaryEntry,
    Language,
    StylisticRegister,
    TranslationOptions,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.gemini_usage import GeminiLimits
from dlx_tray.services import ocr
from dlx_tray.services.glossary import Glossary
from dlx_tray.services.history import HistoryStore
from dlx_tray.services.ocr import Recognition
from dlx_tray.ui.shell import Shell

TEXT = "Hafen\n\nSchalter offen\n\nBoote warten"
RESULT = "HAFEN\n\nSCHALTER OFFEN\n\nBOOTE WARTEN"
type Show = Callable[..., None]


def _translate(request: httpx.Request) -> httpx.Response:
    payload = gemini_input(request)
    note = {"kind": "idiom", "text": "«HAFEN»: a harbour."}
    return gemini_answer(
        {
            "segments": [
                {
                    "index": segment["index"],
                    "text": segment["text"].upper(),
                    "notes": [note] if payload["include_notes"] and not number else [],
                }
                for number, segment in enumerate(payload["segments"])
            ]
        }
    )


@pytest.fixture
def standard() -> FakeTranslator:
    return FakeTranslator()


@pytest.fixture
def show(
    shell: Shell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    standard: FakeTranslator,
) -> Show:
    """Open the picture on the page with AI, as if the constant had changed."""
    monkeypatch.setattr(config, "IMAGES_AI_AVAILABLE", True)
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: recognition())

    def show(**keys: str) -> None:
        client = gemini_client(tmp_path, **keys)
        retry = RetryPolicy(max_attempts=1)
        jobs = {
            True: TranslationJob(translator=client, request_delay=0, retry_policy=retry),
            False: TranslationJob(translator=standard, request_delay=0, retry_policy=retry),
        }

        def refresh() -> None:
            ai = shell.ai_mode
            shell.set_dlx_connection(
                "AI is ready" if ai else "DLX ready",
                jobs[ai] if keys or not ai else None,
                requires_settings=ai and not keys,
                select_job=lambda options, ai: (
                    replace(jobs[True], default_options=options) if ai else jobs[False]
                ),
            )
            shell.set_ai_prices(client if keys else None, GeminiLimits())

        shell.mode_changed.connect(refresh)
        shell.set_history(tmp_path / "history.sqlite3", enabled=True, limit=5)
        open_page(shell, "images")
        use_ai(shell)
        refresh()
        shell.images.open_image(picture())
        qtbot.waitUntil(lambda: shell.images.stage == "ready")
        QTest.qWait(60)

    return show


def _ask(shell: Shell, qtbot: QtBot) -> None:
    click(shell, "image_translate")
    qtbot.waitUntil(
        lambda: bool(shell.ai_problem) or (shell.image_result.stage == "done" and not shell.is_busy)
    )
    QTest.qWait(80)


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def test_the_page_waits_for_its_constant(shell: Shell) -> None:
    open_page(shell, "images")
    assert not config.IMAGES_AI_AVAILABLE and not shell.tools.available
    assert not item(shell, "ai_on").isEnabled() and _text(shell, "ai_on") == "AI · soon"
    shell.tools.set_ai_mode(True)
    assert not shell.ai_mode


@respx.mock
def test_only_the_text_of_an_image_goes_to_ai(
    shell: Shell, qtbot: QtBot, show: Show, standard: FakeTranslator, tmp_path: Path
) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=_translate)
    entries = (GlossaryEntry("Hafen", "порт"),)
    shell.glossary.use((Glossary("Sea", Language.AUTO, Language.UK, id=1), entries))
    show(paid="b")
    click(shell, "ai_notes")
    shell.tools.choose_register("literary")
    # Before the reading nobody can know the price, and the page says so.
    assert _text(shell, "image_state") == "The price is known after the text is read."
    shell.images.read_text()
    qtbot.waitUntil(lambda: shell.images.stage == "text")
    QTest.qWait(80)
    assert _text(shell, "image_state").startswith("Paid: about\u00a01 cent")
    assert not route.called
    _ask(shell, qtbot)
    assert route.call_count == 1 and not standard.calls
    sent = gemini_input(route)
    assert [segment["text"] for segment in sent["segments"]] == TEXT.split("\n\n")
    assert sent["register"] == "literary" and sent["include_notes"]
    # The request is only words. A picture would be a list of parts.
    assert isinstance(json.loads(route.calls.last.request.content)["input"], str)
    assert shell._pictures.images["page-translated"].size() == picture().size()
    assert _text(shell, "image_result_text") == RESULT
    assert item(shell, "image_ai_cost").isVisible()
    assert item(shell, "image_ai_cost").property("words").startswith("AI · paid, ")
    assert [note["text"] for note in shell.image_result.notes] == ["«HAFEN»: a harbour."]
    # A high window shows everything, and a low one the notes behind a button.
    shell.window.resize(1100, 760)
    qtbot.waitUntil(lambda: item(shell, "image_notes_list").isVisible())
    assert not item(shell, "image_notes").isVisible()
    QTest.qWait(50)
    assert all(item(shell, name).height() > 60 for name in ("image_pane", "image_result_pane"))
    shell.window.resize(640, 480)
    qtbot.waitUntil(lambda: item(shell, "image_notes").isVisible())
    assert not item(shell, "image_notes_list").isVisible()
    QTest.qWait(50)
    click(shell, "image_notes")
    assert item(shell, "image_notes_list").isVisible()
    assert not item(shell, "image_result_pane").isVisible()
    QTest.qWait(50)
    click(shell, "image_notes")
    assert item(shell, "image_result_pane").isVisible()
    (entry,) = HistoryStore(tmp_path / "history.sqlite3", 5).list()
    assert entry.provider == "cloud_ai" and entry.annotations is not None

    # The Text page gets the translation with everything about it, on its own sheet of AI.
    assert not shell.uses_ai("text")
    click(shell, "image_open_text")
    assert shell.uses_ai("text") and _text(shell, "result_text") == RESULT
    assert shell.text_cost["paid"] and shell.notes.has_notes
    assert shell.translation.is_current and route.call_count == 1


@respx.mock
def test_other_choices_are_named_on_images(shell: Shell, qtbot: QtBot, show: Show) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=_translate)
    show(free="a")
    _ask(shell, qtbot)
    assert item(shell, "image_ai_cost").property("words").endswith("free")
    assert not _text(shell, "image_state")
    shell.tools.choose_register(StylisticRegister.LITERARY.value)
    assert _text(shell, "image_state") == "Translated in the neutral style."
    assert item(shell, "image_translate").isVisible()
    shell.tools.choose_register("neutral")
    assert not _text(shell, "image_state")
    # Another service is no other choice for AI, and the last translation stays.
    use_ai(shell, False)
    assert shell.image_result.stage == "done" and route.call_count == 1
    assert shell.page_options["images"].analysis_tier is AnalysisTier.STANDARD


@respx.mock
def test_a_problem_stands_on_images(
    shell: Shell, qtbot: QtBot, show: Show, standard: FakeTranslator
) -> None:
    gemini_route(respx, "translate").mock(side_effect=httpx.ReadTimeout("silent"))
    show(paid="b")
    _ask(shell, qtbot)
    problem = shell.ai_problem
    assert problem["page"] == "images" and "Another try: about\u00a01 cent." in str(problem["text"])
    card = item(shell, "image_ai_problem")
    assert card.isVisible() and not shell.failure
    assert item(shell, "nav_images").property("asks")
    # The other pages do not wait for this answer, and show no waves.
    open_page(shell, "text")
    assert not item(shell, "text_problem").isVisible()
    assert item(shell, "ai_waves").opacity() == 0
    open_page(shell, "images")
    assert not standard.calls
    QTest.qWait(50)
    click_item(shell, list_item(shell, "image_ai_problem", "ai_problem_standard"))
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    # DLX gets every paragraph alone.
    assert not shell.ai_mode and [call[0][0] for call in standard.calls] == TEXT.split("\n\n")
    assert _text(shell, "image_result_text") == RESULT
    assert not item(shell, "image_ai_cost").isVisible()


@respx.mock
def test_a_cancelled_image_names_what_it_may_have_cost(
    shell: Shell, qtbot: QtBot, show: Show
) -> None:
    gemini_route(respx, "translate").mock(side_effect=httpx.ReadTimeout("silent"))
    show(paid="b")
    _ask(shell, qtbot)
    shell.answer_problem("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.image_result.stage == ""
    qtbot.waitUntil(lambda: "Google may have charged up to" in shell.status.text)


@respx.mock
def test_another_page_does_not_change_what_was_chosen(
    shell: Shell, qtbot: QtBot, show: Show, standard: FakeTranslator
) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=_translate)
    show(paid="b")
    click(shell, "image_translate")
    # The image is still being read, and the Text page uses DLX.
    open_page(shell, "text")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert route.call_count == 1 and not standard.calls


@respx.mock
def test_what_is_chosen_during_the_reading_counts(
    shell: Shell, qtbot: QtBot, show: Show, standard: FakeTranslator
) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=_translate)
    show(paid="b")
    click(shell, "image_translate")
    assert shell.images.stage == "reading"
    shell.tools.choose_register("literary")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert gemini_input(route)["register"] == "literary"
    # Nothing goes to AI after the user has switched it off.
    shell.images.open_image(picture())
    qtbot.waitUntil(lambda: shell.images.stage == "ready")
    QTest.qWait(60)
    click(shell, "image_translate")
    use_ai(shell, False)
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert route.call_count == 1 and standard.calls


def test_a_glossary_chosen_during_the_reading_goes_to_dlx(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page as it is now, without AI."""
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: recognition())
    seen: list[TranslationOptions] = []

    def select(options: TranslationOptions, ai: bool) -> TranslationJob:
        assert not ai
        seen.append(options)
        return job

    job = TranslationJob(translator=FakeTranslator(), request_delay=0)
    shell.set_dlx_connection("DLX ready", job, select_job=select)
    open_page(shell, "images")
    shell.images.open_image(picture())
    qtbot.waitUntil(lambda: shell.images.stage == "ready")
    QTest.qWait(60)
    click(shell, "image_translate")
    entries = (GlossaryEntry("Hafen", "порт"),)
    shell.glossary.use((Glossary("Sea", Language.AUTO, Language.UK, id=1), entries))
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert [glossary.entries for glossary in seen[-1].term_glossaries] == [entries]


@respx.mock
def test_a_text_without_places_is_a_finished_translation(
    shell: Shell, qtbot: QtBot, show: Show
) -> None:
    gemini_route(respx, "translate").mock(side_effect=_translate)
    show(paid="b")
    messages: list[str] = []
    shell.translation.message_changed.connect(messages.append)
    shell.images.read_text()
    qtbot.waitUntil(lambda: shell.images.stage == "text")
    shell.images.document.setPlainText("Another text")
    QTest.qWait(50)
    _ask(shell, qtbot)
    assert _text(shell, "image_result_text") == "ANOTHER TEXT"
    assert not any("cancelled" in message for message in messages)


@respx.mock
def test_the_keyboard_and_the_notes_of_images(shell: Shell, qtbot: QtBot, show: Show) -> None:
    release = Event()

    def wait(request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return _translate(request)

    gemini_route(respx, "translate").mock(side_effect=wait)
    show(paid="b")
    click(shell, "ai_notes")
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.work.page == "images")
    qtbot.waitUntil(lambda: item(shell, "image_waves").isVisible())
    focused = shell.window.activeFocusItem
    qtbot.waitUntil(lambda: focused() is not None and focused().objectName() == "cancel")
    assert focused().isVisible()
    release.set()
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    QTest.qWait(50)
    click(shell, "image_text_button")
    shell.window.resize(1100, 760)
    notes = item(shell, "image_notes_list")
    qtbot.waitUntil(notes.isVisible)
    click(shell, "ai_notes")
    assert not notes.isVisible()


def test_without_a_key_images_say_what_to_do(shell: Shell, qtbot: QtBot, show: Show) -> None:
    show()
    assert shell.ai_problem["page"] == "images"
    assert item(shell, "image_ai_problem").isVisible()
    assert _text(shell, "ai_problem_title")
    # While DLX is still starting, nothing begins, and the keyboard keeps a visible place.
    shell.mode_changed.connect(lambda: shell.set_dlx_connection("DLX is starting…"))
    click_item(shell, list_item(shell, "image_ai_problem", "ai_problem_standard"))
    QTest.qWait(50)
    assert not shell.ai_mode and not shell.is_busy and not shell.ai_problem
    focused = shell.window.activeFocusItem()
    assert focused is not None and focused.objectName() and focused.isVisible()


def test_a_service_that_has_gone_is_named(
    shell: Shell, qtbot: QtBot, show: Show, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready = Event()

    def recognize(*_args: object, **_options: object) -> Recognition:
        ready.wait(5)
        return recognition()

    show(paid="b")
    monkeypatch.setattr(ocr, "recognize", recognize)
    click(shell, "image_translate")
    open_page(shell, "text")
    shell.set_dlx_connection("DLX ready", None, select_job=lambda _options, _ai: None)
    ready.set()
    qtbot.waitUntil(lambda: bool(shell.images.notice))
    assert shell.images.notice["title"] == "The text was not translated"
    assert shell.image_result.stage == "" and not shell.is_busy
