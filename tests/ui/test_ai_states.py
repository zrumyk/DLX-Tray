"""Waiting, problems and the two translations of the page with AI."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import httpx
import pytest
import respx
from PySide6.QtCore import QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.core.test_pipeline import FakeTranslator
from tests.fakes.fake_gemini import gemini_answer, gemini_client, gemini_route, translate_all
from tests.ui.qml_view import click, click_item, item, list_item, open_page, use_ai

from dlx_tray.core.models import (
    GlossaryEntry,
    Language,
    NoteKind,
    PhilologicalNote,
    RequestReport,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.gemini_usage import GeminiLimits
from dlx_tray.services.glossary import Glossary
from dlx_tray.ui import ai_work
from dlx_tray.ui import shell as shell_module
from dlx_tray.ui.shell import Shell

DAY = "limit: 20 requests per day. Please retry in 2h."
CREDIT = "Your project has exceeded its spend cap."
type Connect = Callable[..., None]


@pytest.fixture
def standard() -> FakeTranslator:
    return FakeTranslator()


@pytest.fixture
def connect(shell: Shell, tmp_path: Path, standard: FakeTranslator) -> Connect:
    """AI and the standard translation like app.py, without a repeat by itself."""

    def connect(limits: GeminiLimits | None = None, **keys: str) -> None:
        client = gemini_client(tmp_path, **keys)
        client._limits = limits or GeminiLimits()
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
                    (replace(jobs[True], default_options=options) if keys else None)
                    if ai
                    else jobs[False]
                ),
            )
            shell.set_ai_prices(client if keys else None, client._limits)

        shell.mode_changed.connect(refresh)
        refresh()

    return connect


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def _button(shell: Shell, action: str) -> QQuickItem:
    card = "text_problem" if shell.ai_problem["page"] == "text" else "file_ai_problem"
    return list_item(shell, card, f"ai_problem_{action}")


def _choose(shell: Shell, action: str) -> None:
    QTest.qWait(30)
    click_item(shell, _button(shell, action))


def _actions(shell: Shell) -> list[str]:
    actions = shell.ai_problem["actions"]
    assert isinstance(actions, list)
    return [action["code"] for action in actions]


def _ask(shell: Shell, qtbot: QtBot, text: str = "Text") -> None:
    shell.translation.source_document.setPlainText(text)
    click(shell, "translate")
    qtbot.waitUntil(lambda: bool(shell.ai_problem) or not shell.is_busy)


def _error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message}})


@pytest.mark.parametrize(
    ("answer", "keys", "title", "words", "actions"),
    [
        (
            _error(429, DAY),
            {"free": "a"},
            "No free requests are left today",
            "They return at",
            ["standard", "paid_key"],
        ),
        (
            _error(402, CREDIT),
            {"paid": "b"},
            "Your Google project has no money for this",
            "cost nothing",
            ["standard", "continue"],
        ),
        (
            httpx.ConnectError("offline"),
            {"free": "a"},
            "No connection to Google",
            "was not sent",
            ["continue", "cancel"],
        ),
        (
            _error(400, "API key not valid. Please pass a valid API key."),
            {"paid": "b"},
            "Google rejected the paid key",
            "Settings",
            ["paid_key", "standard"],
        ),
        (
            httpx.ReadTimeout("silent"),
            {"free": "a"},
            "Gemini did not answer the free key",
            "Another try is free",
            ["continue", "standard"],
        ),
        (
            httpx.ReadTimeout("silent"),
            {"paid": "b"},
            "Gemini did not answer",
            "may have charged for this request. Another try: about\u00a01 cent.",
            ["standard", "continue"],
        ),
        (
            gemini_answer({"segments": []}),
            {"paid": "b"},
            "The translation has stopped",
            "This translation has already cost",
            ["standard", "continue"],
        ),
        (
            _error(503, "overloaded"),
            {"paid": "b"},
            "The translation has stopped",
            "unavailable",
            ["continue", "standard"],
        ),
    ],
)
@respx.mock
def test_every_problem_names_what_helps(
    shell: Shell,
    qtbot: QtBot,
    connect: Connect,
    answer: httpx.Response | Exception,
    keys: dict[str, str],
    title: str,
    words: str,
    actions: list[str],
) -> None:
    gemini_route(respx, "translate").mock(side_effect=[answer] * 2)
    use_ai(shell)
    connect(**keys)
    _ask(shell, qtbot)
    if words == "This translation has already cost":
        assert "Another try: about\u00a01 cent." in str(shell.ai_problem["text"])
    problem = shell.ai_problem
    assert problem["title"] == title and words in str(problem["text"])
    assert _actions(shell) == actions and problem["page"] == "text"
    # It is no dialog: the page stays in sight and other pages can be opened.
    assert not shell.failure and not shell.dialog_open
    assert shell.work.title == "The translation waits for your answer" and not shell.work.note
    assert _text(shell, "ai_problem_title") == title
    assert _text(shell, "ai_work_title") == shell.work.title
    qtbot.waitUntil(lambda: _button(shell, actions[0]).hasActiveFocus())
    open_page(shell, "history")
    assert shell.ai_problem == problem
    open_page(shell, "text")
    shell.answer_problem("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.ai_problem and not item(shell, "text_problem").isVisible()


@respx.mock
def test_a_useless_answer_after_a_good_one_is_not_free_to_repeat(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        good = b"Second" not in request.content
        return translate_all(request) if good else gemini_answer({"segments": []})

    gemini_route(respx, "translate").mock(side_effect=respond)
    use_ai(shell)
    connect(paid="b")
    # Two blocks, which are sent at the same time.
    _ask(shell, qtbot, f"{'First. ' * 900}\n\n{'Second. ' * 900}")
    problem = shell.ai_problem
    assert _actions(shell)[0] == "cancel" and "has already cost" in str(problem["text"])
    assert "1 of 2 parts are translated and stay." in str(problem["text"])
    shell.answer_problem("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)


@respx.mock
def test_the_keyboard_has_a_place_after_an_answer(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    silence = Event()

    def wait(request: httpx.Request) -> httpx.Response:
        silence.wait(5)
        return translate_all(request)

    route = gemini_route(respx, "translate").mock(return_value=_error(402, CREDIT))
    use_ai(shell)
    connect(paid="b")
    _ask(shell, qtbot)
    route.mock(side_effect=wait)
    _choose(shell, "continue")
    assert item(shell, "cancel").hasActiveFocus()
    silence.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert _text(shell, "result_text") == "Translated Text"
    qtbot.waitUntil(lambda: item(shell, "translate").hasActiveFocus())


@respx.mock
def test_a_waiting_problem_stays_in_sight(
    shell: Shell, qtbot: QtBot, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    gemini_route(respx, "translate").mock(return_value=_error(402, CREDIT))
    use_ai(shell)
    connect(paid="b")
    _ask(shell, qtbot)
    monkeypatch.setattr(shell, "_tray", Mock())
    monkeypatch.setattr(shell_module.QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    assert not shell.close_requested() and shell.window.isVisible()
    shell.answer_problem("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.close_requested() and not shell.window.isVisible()


@respx.mock
def test_a_spend_limit_names_its_period_and_leads_to_it(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=translate_all)
    use_ai(shell)
    connect(GeminiLimits(daily_usd=0.001), paid="b")
    _ask(shell, qtbot)
    assert shell.ai_problem["title"] == "The request could pass your limit for the day"
    assert "$0.00 of $0.00 is spent today. The request was not sent." in str(
        shell.ai_problem["text"]
    )
    assert _actions(shell) == ["standard", "daily_limit"]
    shell.answer_problem("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    connect(GeminiLimits(monthly_usd=0.001), paid="b")
    _ask(shell, qtbot)
    assert shell.ai_problem["title"] == "The request could pass your limit for the month"
    assert _actions(shell) == ["standard", "monthly_limit"] and not route.called
    requested: list[str] = []
    shell.settings.field_requested.connect(requested.append)
    _choose(shell, "monthly_limit")
    # The settings can change only after the end of the work.
    qtbot.waitUntil(lambda: bool(requested))
    assert requested == ["gemini_monthly_limit"] and not shell.is_busy


@respx.mock
def test_the_standard_translation_takes_over(
    shell: Shell, qtbot: QtBot, connect: Connect, standard: FakeTranslator
) -> None:
    gemini_route(respx, "translate").mock(return_value=_error(429, DAY))
    use_ai(shell)
    connect(free="a")
    _ask(shell, qtbot, "Harbour")
    assert not standard.calls
    _choose(shell, "standard")
    qtbot.waitUntil(lambda: _text(shell, "result_text") == "HARBOUR")
    assert not shell.ai_mode and len(standard.calls) == 1
    assert item(shell, "ai_off").property("checked")


@respx.mock
def test_a_finished_part_stays_and_the_rest_can_go_on(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    first, second = "One " * 2_900, "Two " * 2_900
    broken = [True]

    def respond(request: httpx.Request) -> httpx.Response:
        if "Two" in request.content.decode() and broken:
            raise httpx.ReadTimeout("silent")
        return translate_all(request)

    gemini_route(respx, "translate").mock(side_effect=respond)
    use_ai(shell)
    connect(paid="b")
    _ask(shell, qtbot, f"{first}\n\n{second}\n\nThree")
    assert "1 of 3 parts are translated and stay." in str(shell.ai_problem["text"])
    # Nobody pays twice by a quick click.
    assert _actions(shell)[:2] == ["cancel", "continue"]
    assert _text(shell, "result_text").startswith("Translated One")
    broken.clear()
    _choose(shell, "continue")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert "Three" in _text(shell, "result_text") and not shell.ai_problem
    assert str(shell.text_cost["text"]).startswith("paid, up to ")


@respx.mock
def test_leaving_it_so_keeps_the_part_also_behind_the_switch(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    first, second = "One " * 2_900, "Two " * 2_900

    def respond(request: httpx.Request) -> httpx.Response:
        if "Two" in request.content.decode():
            raise httpx.ReadTimeout("silent")
        return translate_all(request)

    gemini_route(respx, "translate").mock(side_effect=respond)
    use_ai(shell)
    connect(paid="b")
    _ask(shell, qtbot, f"{first}\n\n{second}")
    _choose(shell, "cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    part = _text(shell, "result_text")
    assert (
        part.startswith("Translated One") and "Google may have charged up to" in shell.status.text
    )
    use_ai(shell, False)
    assert _text(shell, "result_text") == ""
    use_ai(shell)
    assert _text(shell, "result_text") == part and shell.text_cost["paid"]


def test_without_a_key_the_page_says_what_to_do(shell: Shell, connect: Connect) -> None:
    connect()
    assert not shell.ai_problem
    use_ai(shell)
    assert shell.ai_problem["title"] == "AI needs a Gemini key" and not shell.ai_problem["waits"]
    assert item(shell, "text_problem").isVisible()
    # The user can still type.
    QTest.qWait(30)
    assert not _button(shell, "free_key").hasActiveFocus()
    _choose(shell, "standard")
    assert not shell.ai_mode and not shell.ai_problem
    use_ai(shell)
    # The other page says the same.
    open_page(shell, "files")
    use_ai(shell)
    assert shell.ai_problem["page"] == "files"
    open_page(shell, "text")
    assert shell.ai_problem["page"] == "text"
    requested: list[str] = []
    shell.settings.field_requested.connect(requested.append)
    _choose(shell, "free_key")
    assert requested == ["gemini_free_key"]
    # The keyboard is in the field of the key, not on the hidden page.
    focused: QQuickItem | None = shell.window.activeFocusItem()
    while focused is not None and focused.property("plan") is None:
        focused = focused.parentItem()
    assert focused is not None and focused.property("plan") == "free"


@respx.mock
def test_a_problem_of_a_file_stands_on_its_page(
    shell: Shell, qtbot: QtBot, connect: Connect, tmp_path: Path
) -> None:
    gemini_route(respx, "translate").mock(return_value=_error(402, CREDIT))
    path = tmp_path / "one.txt"
    path.write_text("Text", encoding="utf-8")
    open_page(shell, "files")
    use_ai(shell)
    connect(paid="b")
    shell.open_file(QUrl.fromLocalFile(str(path)))
    qtbot.waitUntil(lambda: shell.translation.can_translate)
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: bool(shell.ai_problem))
    assert shell.ai_problem["page"] == "files" and item(shell, "file_ai_problem").isVisible()
    open_page(shell, "text")
    assert not item(shell, "text_problem").isVisible()
    assert item(shell, "nav_files").property("asks") and not item(shell, "nav_text").property(
        "asks"
    )
    # Another translation has to wait, and the exit withdraws the question.
    shell.operations.cancel()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.ai_problem


@respx.mock
def test_both_translations_stay_until_the_text_changes(
    shell: Shell, qtbot: QtBot, connect: Connect, standard: FakeTranslator
) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=translate_all)
    connect(paid="b")
    shell.translation.source_document.setPlainText("Harbour")
    click(shell, "translate")
    qtbot.waitUntil(lambda: _text(shell, "result_text") == "HARBOUR" and not shell.is_busy)
    use_ai(shell)
    # A switch sends nothing. The sheet waits for the button.
    assert _text(shell, "result_text") == "" and not route.called
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert _text(shell, "result_text") == "Translated Harbour"
    use_ai(shell, False)
    assert _text(shell, "result_text") == "HARBOUR" and not shell.text_cost
    use_ai(shell)
    assert _text(shell, "result_text") == "Translated Harbour" and shell.text_cost["paid"]
    assert (route.call_count, len(standard.calls)) == (1, 1)
    shell.translation.source_document.setPlainText("Harbour two")
    use_ai(shell, False)
    assert _text(shell, "result_text") == ""
    # The old translation does not come back as one of the new text.
    use_ai(shell)
    assert _text(shell, "result_text") == ""
    # The same text in another language is another translation too.
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert _text(shell, "result_text") == "Translated Harbour two"
    shell.translation.choose_target("DE")
    use_ai(shell, False)
    use_ai(shell)
    assert _text(shell, "result_text") == ""


def test_a_long_translation_comes_back_whole(shell: Shell, qtbot: QtBot) -> None:
    long = "Harbour\n" * 40_000
    translation = shell.translation
    shell.set_dlx_connection("ready", TranslationJob(translator=FakeTranslator()))
    translation.source_document.setPlainText("Harbour")
    translation.replace_text(translation.result_document, long)
    qtbot.waitUntil(lambda: not translation.is_loading)
    translation._mark_current("Harbour", long, "DLX")
    use_ai(shell)
    assert _text(shell, "result_text") == ""
    use_ai(shell, False)
    assert translation.is_loading
    # Half of it would be kept as the whole one.
    shell.tools.set_ai_mode(True)
    assert not shell.ai_mode
    qtbot.waitUntil(lambda: not translation.is_loading)
    shell.tools.set_ai_mode(True)
    assert shell.ai_mode and _text(shell, "result_text") == ""
    shell.tools.set_ai_mode(False)
    qtbot.waitUntil(lambda: not translation.is_loading)
    assert translation.savable is not None and _text(shell, "result_text") == long


@respx.mock
def test_notes_come_back_with_their_translation(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    notes = [{"kind": "idiom", "text": "«Гавань»: kept"}]
    answer = gemini_answer({"segments": [{"index": 0, "text": "Гавань", "notes": notes}]})
    gemini_route(respx, "translate").mock(return_value=answer)
    use_ai(shell)
    connect(paid="b")
    click(shell, "ai_notes")
    shell.translation.source_document.setPlainText("Harbour")
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.notes.annotations is not None
    kept = shell.notes.annotations.segments[0].notes
    assert kept == (PhilologicalNote(NoteKind.IDIOM, "«Гавань»: kept"),)
    use_ai(shell, False)
    assert shell.notes.annotations is None
    use_ai(shell)
    assert shell.notes.annotations is not None
    assert shell.notes.annotations.segments[0].notes == kept


@respx.mock
def test_other_choices_are_named_and_send_nothing(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    route = gemini_route(respx, "translate").mock(side_effect=translate_all)
    use_ai(shell)
    connect(paid="b")
    shell.translation.choose_source("EN")
    shell.translation.source_document.setPlainText("Harbour")
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    note = item(shell, "text_made_differently")
    assert not note.isVisible()
    shell.tools.choose_register("literary")
    assert note.isVisible() and note.property("text") == "Translated in the neutral style."
    shell.tools.choose_register("neutral")
    assert not note.isVisible()
    shell.tools.set_deep(True)
    assert note.property("text") == "Translated with other choices for AI."
    shell.tools.set_deep(False)
    entries = (GlossaryEntry("Harbour", "гавань"),)
    shell.glossary.use((Glossary("Sea", Language.EN, Language.UK, id=1), entries))
    assert note.property("text") == "Translated with other terms." and route.call_count == 1
    QTest.qWait(30)
    click(shell, "translate_with_choices")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert route.call_count == 2 and not note.isVisible()
    use_ai(shell, False)
    assert not note.isVisible()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    now = [100.0]
    monkeypatch.setattr(ai_work, "monotonic", lambda: now[0])
    yield now


@respx.mock
def test_waiting_names_the_key_and_the_time(
    shell: Shell, qtbot: QtBot, connect: Connect, clock: list[float]
) -> None:
    release = Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        while not release.is_set():
            await asyncio.sleep(0.01)
        return translate_all(request)

    gemini_route(respx, "translate").mock(side_effect=respond)
    use_ai(shell)
    connect(free="a", paid="b")
    shell.translation.source_document.setPlainText("Text")
    click(shell, "translate")
    try:
        work = shell.work
        qtbot.waitUntil(lambda: bool(work._asked))
        assert (work.title, work.note) == ("AI reads and translates", "Free key · 0 s")
        assert item(shell, "ai_work_title").isVisible()
        clock[0] += 4
        assert work.note == "Free key · 4 s"
        # Half of the 20 seconds are over, so the page says what comes next.
        clock[0] += 13
        assert (work.title, work.note) == ("No answer yet", "The paid key in 3 s")
        cost = shell.translation.job_cost
        assert cost is not None
        (free,) = cost.open
        cost.add(RequestReport(free.id, "free", "lost"))
        cost.add(RequestReport(99, "paid", "sent", 0.04, exact=False))
        shell.translation.cost_changed.emit()
        assert (work.title, work.note) == ("The paid key is working", "About\u00a01 cent · 0 s")
        assert work.paid
        clock[0] += 2
        cost.add(RequestReport(98, "paid", "answered", 0.012))
        assert work.note == "1.2 cents so far · 2 s"
    finally:
        release.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.work.title and not item(shell, "ai_work_title").isVisible()


def test_a_pause_of_the_free_key_is_counted_down(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    from dlx_tray.core.models import FreeLimitPause

    monkeypatch.setattr(type(shell.operations), "is_busy", property(lambda _self: True))
    job = TranslationJob(translator=FakeTranslator())
    shell.set_dlx_connection("ready", job)
    shell.operations._worker = shell.translation._create_worker(
        "Text", Language.EN, Language.UK, shell.tools.options, ai=True
    )
    shell.operations._can_cancel = True
    shell.translation._retry_waits = {1: (clock[0] + 6, FreeLimitPause)}
    work = shell.work
    assert work.pausing and work.title == "A short pause"
    assert work.note == "Limit of the free key · 6 s left"
    # A request that is open goes before a pause.
    assert shell.translation.job_cost is not None
    shell.translation.job_cost.add(RequestReport(1, "paid", "sent", 0.01, exact=False))
    work._request_changed()
    assert not work.pausing and work.title == "The paid key is working"
    monkeypatch.undo()
    shell.translation.job_cost = None
