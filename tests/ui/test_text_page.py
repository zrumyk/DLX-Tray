"""Translate a text on the QML page with a scripted DLX server."""

import sys
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Event
from time import perf_counter

import pytest
from PySide6.QtCore import Q_ARG, QMetaObject, QMimeData, QPointF, Qt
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
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory
from tests.ui.qml_view import click, drag, item

from dlx_tray.config import UiLanguage
from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.history import HistoryEntry
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text
from dlx_tray.ui.workers import FileIOWorker

LONG = "\n".join(f"{number} " + "word\u00a0" * 40 for number in range(2_500))


def _source(shell: Shell) -> str:
    return document_text(shell.translation.source_document)


def _result(shell: Shell) -> str:
    return document_text(shell.translation.result_document)


def _press(
    shell: Shell,
    key: Qt.Key,
    modifier: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    QTest.keyClick(shell.window, key, modifier)


def _loaded(shell: Shell) -> bool:
    return not shell.translation.is_loading


def test_text_is_translated_and_copied(
    shell: Shell, qtbot: QtBot, fake_dlx: FakeDLXFactory
) -> None:
    source, translate, copy = (
        item(shell, name) for name in ("source_text", "translate", "copy_result")
    )
    assert source.hasActiveFocus()
    assert not translate.isEnabled() and not copy.isEnabled()
    requests: list[list[str]] = []
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = lambda texts, step: requests.append(texts) or step
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=translator))
        for letter in "ONE TWO":
            _press(shell, Qt.Key(ord(letter)))
        assert _source(shell) == "one two"
        assert item(shell, "counter").property("text") == "Characters: 7"
        assert translate.isEnabled() and not item(shell, "cancel").isVisible()
        _press(shell, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        assert item(shell, "cancel").isVisible() and not translate.isEnabled()
        assert not item(shell, "source_languages").isEnabled()
        qtbot.waitUntil(translate.isEnabled)
        assert requests == [["one two"]]
    # The shortcut must not add a line to the text.
    assert _source(shell) == "one two"
    assert _result(shell) == "[UK] one two"
    assert shell.status.text == "Translation complete."
    assert not item(shell, "cancel").isVisible()
    # The clipboard must keep the spaces that QTextDocument would replace.
    shell.translation.result_document.setPlainText("5\u00a0km")
    click(shell, "copy_result")
    assert QGuiApplication.clipboard().text() == "5\u00a0km"


def test_cursor_fits_the_letters_and_flashes(shell: Shell, qtbot: QtBot) -> None:
    pane, area = item(shell, "source_pane"), item(shell, "source_text")
    qtbot.waitUntil(area.hasActiveFocus)
    # Nothing was typed, so there is nothing to undo.
    assert not shell.translation.source_document.isUndoAvailable()
    _press(shell, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    line, caret = area.property("cursorRectangle"), item(shell, "source_text_caret")
    top = caret.mapToItem(area, QPointF(0, 0)).y()
    assert line.top() <= top and top + caret.height() <= line.bottom()
    assert caret.height() < line.height()
    # The hint starts where the first letter will stand.
    hint = item(shell, "source_text_hint")
    left = hint.mapToItem(pane, QPointF(0, 0)).x()
    assert 0 <= left - area.mapToItem(pane, line.topLeft()).x() <= 2
    qtbot.waitUntil(lambda: not caret.isVisible())
    _press(shell, Qt.Key.Key_A)
    assert caret.isVisible() and not hint.isVisible()


def _drop(shell: Shell, text: str) -> bool:
    data = QMimeData()
    data.setText(text)
    position = item(shell, "source_text").mapToScene(QPointF(30, 30))
    action, button = Qt.DropAction.CopyAction, Qt.MouseButton.LeftButton
    plain = Qt.KeyboardModifier.NoModifier
    enter = QDragEnterEvent(position, action, data, button, plain)
    QApplication.sendEvent(shell.window, enter)
    if not enter.isAccepted():
        QApplication.sendEvent(shell.window, QDragLeaveEvent())
        return False
    QApplication.sendEvent(shell.window, QDropEvent(position, action, data, button, plain))
    return True


def test_source_is_locked_during_a_translation(
    shell: Shell, qtbot: QtBot, fake_dlx: FakeDLXFactory
) -> None:
    control = Qt.KeyboardModifier.ControlModifier
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=translator))
        for letter in "ABCD":
            _press(shell, Qt.Key(ord(letter)))
        source = item(shell, "source_text")
        QMetaObject.invokeMethod(source, "select", Q_ARG(int, 3), Q_ARG(int, 1))
        QGuiApplication.clipboard().setText("pasted")
        shell.translate()
        assert shell.is_busy
        _press(shell, Qt.Key.Key_X)
        _press(shell, Qt.Key.Key_V, control)
        _press(shell, Qt.Key.Key_Z, control)
        assert not _drop(shell, "dropped")
        assert _source(shell) == "abcd"
        # The locked text shows no cursor, so its frame shows the focus.
        assert item(shell, "source_text_focus").isVisible()
        qtbot.waitUntil(lambda: not shell.is_busy)
    assert source.property("selectedText") == "bc" and source.property("cursorPosition") == 1
    assert _result(shell) == "[UK] abcd"
    assert not item(shell, "source_text_focus").isVisible()
    _press(shell, Qt.Key.Key_X)
    assert _source(shell) == "axd"


def test_long_texts_are_browsed_with_the_keyboard(shell: Shell) -> None:
    translation = shell.translation
    text = "\n".join(str(number) for number in range(200))
    translation.replace_text(translation.source_document, text)
    translation.replace_text(translation.result_document, text)
    source, result = item(shell, "source_text"), item(shell, "result_text")
    source_view, result_view = source.parentItem().parentItem(), result.parentItem().parentItem()
    _press(shell, Qt.Key.Key_PageDown)
    position = source.property("cursorPosition")
    assert position > 0
    _press(shell, Qt.Key.Key_PageDown, Qt.KeyboardModifier.ShiftModifier)
    assert source.property("selectionStart") == position < source.property("selectionEnd")
    assert source_view.property("contentY") > 0
    _press(shell, Qt.Key.Key_PageUp)
    _press(shell, Qt.Key.Key_PageUp)
    assert source.property("cursorPosition") == source_view.property("contentY") == 0

    assert not item(shell, "result_text_focus").isVisible()
    result.forceActiveFocus()
    assert item(shell, "result_text_focus").isVisible()
    offsets = []
    for key in (Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp, Qt.Key.Key_Up):
        _press(shell, key)
        offsets.append(result_view.property("contentY"))
    assert 0 < offsets[0] == offsets[2] < offsets[1] and offsets[3] == 0
    _press(shell, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
    assert (
        result_view.property("contentY")
        == result_view.property("contentHeight") - result_view.height()
    )
    # New parts of the result must not move the view, even with the cursor at their end.
    translation.replace_text(translation.result_document, "")
    result.setProperty("cursorPosition", 0)
    for _ in range(3):
        translation._append_result(text)
    assert result.property("cursorPosition") > 0 and result_view.property("contentY") == 0


def test_language_detected_during_loading_is_kept(shell: Shell, qtbot: QtBot) -> None:
    translation = shell.translation
    translation.replace_text(translation.source_document, LONG)
    translation._show_finished(JobResult("", Language.EN))
    assert translation.is_loading
    qtbot.waitUntil(lambda: _loaded(shell))
    assert translation.detected_source == Language.EN


def test_translate_opens_settings_when_the_connection_needs_them(
    shell: Shell, qtbot: QtBot
) -> None:
    shell.set_dlx_connection("Add a server", requires_settings=True)
    shell.translation.replace_text(shell.translation.source_document, "text")
    with qtbot.waitSignal(shell.settings_requested):
        click(shell, "translate")


def test_long_text_loads_in_slices(shell: Shell, qtbot: QtBot) -> None:
    translation = shell.translation
    source, result = translation.source_document, translation.result_document
    translation.set_connection(
        "DLX ready", TranslationJob(translator=DeeplxTranslator("http://127.0.0.1:9", "unused"))
    )
    translation._show_finished(JobResult("", Language.EN))
    translation.replace_text(source, "old " * 5_000)
    # A newer text replaces one that is still loading.
    translation.replace_text(source, LONG)
    area = item(shell, "source_text")
    assert translation.is_loading and area.property("readOnly")
    assert not translation.can_translate and not translation.can_swap
    _press(shell, Qt.Key.Key_X)
    qtbot.waitUntil(lambda: _loaded(shell))
    assert _source(shell) == LONG
    assert not area.property("readOnly") and translation.can_translate
    assert area.property("cursorPosition") == 0
    assert not source.isUndoAvailable() and source.isUndoRedoEnabled()

    translation.replace_text(result, LONG.upper())
    assert not item(shell, "copy_result").isEnabled()
    translation.source_language = Language.EN
    qtbot.waitUntil(lambda: _loaded(shell))
    translation.swap()
    qtbot.waitUntil(lambda: _loaded(shell))
    assert _source(shell) == LONG.upper() and _result(shell) == LONG


def test_long_paste_is_one_undo_step(shell: Shell, qtbot: QtBot) -> None:
    control = Qt.KeyboardModifier.ControlModifier
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("short")
    _press(shell, Qt.Key.Key_V, control)
    assert _source(shell) == "short"
    clipboard.setText(LONG)
    _press(shell, Qt.Key.Key_A, control)
    _press(shell, Qt.Key.Key_V, control)
    assert shell.translation.is_loading
    _press(shell, Qt.Key.Key_Z, control)
    qtbot.waitUntil(lambda: _loaded(shell))
    assert _source(shell) == LONG
    _press(shell, Qt.Key.Key_Z, control)
    assert _source(shell) == "short"
    _press(shell, Qt.Key.Key_Y, control)
    assert _source(shell) == LONG


def test_text_drop_menu_and_tab_order(shell: Shell, qtbot: QtBot) -> None:
    source = item(shell, "source_text")
    assert _drop(shell, "dropped")
    assert _source(shell) == "dropped"

    click(shell, "source_text", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: item(shell, "select_all").isVisible())
    assert not item(shell, "cut").isEnabled()
    click(shell, "select_all")
    qtbot.waitUntil(lambda: not item(shell, "select_all").isVisible())
    assert source.property("selectedText") == "dropped"

    source.forceActiveFocus()
    # The swap is off without a known language.
    order = (
        "translate_while_typing",
        "translate",
        "target_languages",
        "glossary_button",
        "result_text",
    )
    for name in order:
        _press(shell, Qt.Key.Key_Tab)
        assert item(shell, name).hasActiveFocus(), name
    assert _source(shell) == "dropped"
    for _ in order:
        _press(shell, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert source.hasActiveFocus()
    for name in ("clear_source", "source_languages"):
        _press(shell, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        assert item(shell, name).hasActiveFocus(), name


def _count_requests(server: FakeDLX) -> list[str]:
    steps: list[str] = []

    def count(_texts: list[str], step: str) -> str:
        steps.append(step)
        return step

    server.on_request = count
    return steps


@pytest.fixture
def failing(shell: Shell, qtbot: QtBot) -> Callable[[DeeplxTranslator, str, int | None], None]:
    def start(translator: DeeplxTranslator, text: str, max_units: int | None) -> None:
        job = TranslationJob(
            translator=translator, request_delay=0, retry_policy=RetryPolicy(max_attempts=1)
        )
        if max_units is not None:
            job = TranslationJob(
                translator=translator,
                max_units=max_units,
                request_delay=0,
                retry_policy=RetryPolicy(max_attempts=1),
            )
        shell.set_dlx_connection("DLX ready", job)
        shell.translation.replace_text(shell.translation.source_document, text)
        click(shell, "translate")
        qtbot.waitUntil(item(shell, "failure_cancel").hasActiveFocus)

    return start


@pytest.mark.parametrize(
    "action", ["continue", "skip", "cancel", "return", "escape", "close window"]
)
def test_failure_dialog_actions(
    shell: Shell,
    qtbot: QtBot,
    fake_dlx: FakeDLXFactory,
    failing: Callable[[DeeplxTranslator, str, int | None], None],
    action: str,
) -> None:
    first, second, third = (letter * 750 + "." for letter in "abc")
    prefix = f"[UK] {first}\n\n"
    expected = {
        "continue": f"{prefix}[UK] {second[::-1]}\n\n[UK] {third}",
        "skip": f"{prefix}{second}\n\n[UK] {third[::-1]}",
    }.get(action, prefix)
    failures = ["503", "503"] if action == "continue" else ["503"]
    with (
        fake_dlx(["ok", *failures, "reverse"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        failing(translator, f"{first}\n\n{second}\n\n{third}", 751)
        heading = item(shell, "failure_heading")
        assert heading.property("text") == "Translation failed in paragraph 2 of 3."
        assert "provider is unavailable" in item(shell, "failure_reason").property("text")
        assert _result(shell) == prefix
        assert item(shell, "progress").property("value") == 1
        # The dialog blocks everything behind it.
        requests = _count_requests(server)
        _press(shell, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        assert heading.isVisible() and not requests
        with qtbot.waitSignal(shell.diagnostics_requested):
            click(shell, "failure_diagnostics")
        shell.diagnostics_finished.emit("Copied.")
        assert item(shell, "failure_feedback").property("text") == "Copied."

        if action == "continue":
            click(shell, "failure_continue")
            qtbot.waitUntil(lambda: len(requests) == 1)
            qtbot.waitUntil(lambda: bool(shell.failure))
            qtbot.waitUntil(item(shell, "failure_cancel").hasActiveFocus)
            click(shell, "failure_continue")
        elif action in {"skip", "cancel"}:
            click(shell, f"failure_{action}")
        elif action == "return":
            item(shell, "failure_cancel").forceActiveFocus()
            _press(shell, Qt.Key.Key_Return)
        elif action == "escape":
            _press(shell, Qt.Key.Key_Escape)
        else:
            assert not shell.window.close()
        qtbot.waitUntil(lambda: not shell.is_busy)
        qtbot.waitUntil(lambda: not heading.isVisible())
        assert _result(shell) == expected
        if action == "close window":
            assert shell.is_closed and not shell.window.isVisible()
            return
        done = action in {"continue", "skip"}
        assert shell.status.text == ("Translation complete." if done else "Translation cancelled.")


def test_failed_group_asks_once_and_restores_a_hidden_window(
    shell: Shell,
    qtbot: QtBot,
    fake_dlx: FakeDLXFactory,
    failing: Callable[[DeeplxTranslator, str, int | None], None],
) -> None:
    long = "a" * 1500
    with (
        fake_dlx(["ok", "503", "503", "reverse"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        failing(translator, f"{long}\n\none\n\ntwo\n\nsix", None)
        assert (
            shell.failure["heading"]
            == "Translation failed. Affected paragraphs: 3, starting with 2 of 4."
        )
        assert "Continue retries all of them in one request." in shell.failure["choices"]
        shell.window.hide()
        shell.answer_failure("continue")
        qtbot.waitUntil(lambda: bool(shell.failure))
        assert shell.window.isVisible()
        shell.answer_failure("continue")
        qtbot.waitUntil(lambda: not shell.is_busy)
    assert _result(shell) == f"[UK] {long}\n\n[UK] eno\n\n[UK] owt\n\n[UK] xis"


def test_question_is_never_hidden_in_the_tray(
    shell: Shell,
    fake_dlx: FakeDLXFactory,
    failing: Callable[[DeeplxTranslator, str, int | None], None],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    assert shell.enable_tray(QIcon(icon), lambda: 0.0)
    with (
        fake_dlx(["503"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        failing(translator, "text", None)
        shell.window.close()
        assert shell.window.isVisible() and shell.failure
        shell.window.showMinimized()
        QApplication.processEvents()
        assert shell.window.isVisible() and shell.failure
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)
    shell.window.showNormal()
    shell.window.close()
    assert not shell.window.isVisible() and not shell.is_closed


# Tracing for the coverage costs a third more time. The CI runs this again without it.
@pytest.mark.skipif("coverage" in sys.modules, reason="timing is meaningless under coverage")
def test_typing_performance_in_a_long_text(shell: Shell, qtbot: QtBot) -> None:
    text = ("word " * 200 + "\n\n") * 500
    started = perf_counter()
    shell.translation.replace_text(shell.translation.source_document, text)
    longest = perf_counter() - started
    while shell.translation.is_loading:
        started = perf_counter()
        QApplication.processEvents()
        longest = max(longest, perf_counter() - started)
    assert _source(shell) == text
    # No step may freeze the window for longer than a noticeable pause.
    assert longest < 0.25
    area = item(shell, "source_text")
    area.setProperty("cursorPosition", 1000)
    elapsed: list[float] = []
    for _ in range(11):
        started = perf_counter()
        _press(shell, Qt.Key.Key_X)
        elapsed.append(perf_counter() - started)
    # The median tolerates a pause caused by another process.
    assert sorted(elapsed)[5] < 0.01, elapsed


def test_border_between_the_texts_can_be_dragged(shell: Shell) -> None:
    source, result = item(shell, "source_pane"), item(shell, "result_pane")
    QTest.qWait(50)
    before, total = source.width(), source.width() + result.width()
    # The border of the source sheet is drawn beside its text.
    assert abs(before - result.width()) <= 3
    divider = item(shell, "divider")
    # The scroll bar of the source stays free.
    assert divider.mapToItem(source, 0.0, 0.0).x() >= before
    drag(shell, "divider", 120)
    assert abs(source.width() - before - 120) <= 1
    assert source.width() + result.width() == total
    # Both texts keep room for their buttons, and the part survives a resize.
    drag(shell, "divider", 600)
    assert result.width() == 303
    # A drag past the limit is not remembered for a wider window.
    window_width = shell.window.width()
    shell.window.resize(window_width + 400, shell.window.height())
    QTest.qWait(50)
    assert result.width() > 300
    shell.window.resize(window_width, shell.window.height())
    QTest.qWait(50)
    drag(shell, "divider", -100)
    share = source.width() / total
    shell.window.resize(shell.window.width() + 200, shell.window.height())
    QTest.qWait(50)
    assert source.width() / (source.width() + result.width()) == pytest.approx(share, abs=0.01)


@pytest.mark.parametrize("text", ["short text", "One line of a long text.\n" * 4_000])
def test_cross_clears_both_texts_and_undo_brings_the_source_back(
    shell: Shell, qtbot: QtBot, text: str
) -> None:
    clear = item(shell, "clear_source")
    assert not clear.isVisible()
    QGuiApplication.clipboard().setText(text)
    item(shell, "source_text").forceActiveFocus()
    _press(shell, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: _loaded(shell) and clear.isVisible())
    shell.translation._show_finished(JobResult("Result", Language.EN))
    shell.translation.result_document.setPlainText("Result")
    click(shell, "clear_source")
    assert _source(shell) == "" and _result(shell) == ""
    assert item(shell, "source_text").hasActiveFocus() and not clear.isVisible()
    _press(shell, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert _source(shell) == text


@pytest.mark.parametrize("state", ["paused", "stopped", "too_long", "failed"])
def test_notes_while_typing_can_be_read_in_a_narrow_window(
    shell: Shell, qtbot: QtBot, state: str
) -> None:
    shell.window.resize(640, 700)
    shell.automatic.set_enabled(True)
    shell.translation.replace_text(shell.translation.source_document, "One")
    shell.automatic._state = state  # type: ignore[assignment]
    shell.automatic.changed.emit()
    counter = item(shell, "counter")
    qtbot.waitUntil(lambda: shell.automatic.note in counter.property("text"))
    assert counter.property("text").startswith("Characters: 3 · ")
    qtbot.waitUntil(lambda: counter.property("paintedHeight") <= counter.height())
    assert not counter.property("truncated")


@pytest.mark.parametrize("language", ["en", "uk"])
@pytest.mark.parametrize("width", [640, 1100])
def test_an_operation_shows_its_progress_and_locks_the_page(
    qapp: QApplication, shell: Shell, qtbot: QtBot, language: UiLanguage, width: int
) -> None:
    shell.window.resize(width, 600)
    with interface_language(qapp, language):
        shell._engine.retranslate()
        release = Event()

        def wait() -> None:
            release.wait(20)

        worker = FileIOWorker(wait)
        # The text belongs to a file on the other page.
        shell.operations.start(worker, shell.tr("Opening file…"), cancellable=True)
        text, switch = item(shell, "progress_text"), item(shell, "translate_while_typing")
        qtbot.waitUntil(text.isVisible)
        assert item(shell, "cancel").isVisible() and not switch.isEnabled()
        assert not item(shell, "copy_result").isVisible()
        sentence = shell.translation.tr(
            "File translation · Segments completed {processed} of {total}"
        )
        shell.operations._text = sentence.format(processed=1_234, total=5_678)
        shell.operations.progress_changed.emit()
        qtbot.waitUntil(lambda: "1234" in text.property("text"))
        # Beside Cancel the text has the whole width, on two lines if needed.
        cancel, pane = item(shell, "cancel"), item(shell, "result_pane")
        qtbot.waitUntil(lambda: text.width() + cancel.width() >= pane.width() - 60)
        release.set()
        qtbot.waitUntil(lambda: not shell.is_busy)
    assert item(shell, "copy_result").isVisible()


def test_heading_keeps_the_language_while_an_answer_is_expected(shell: Shell, qtbot: QtBot) -> None:
    heading = item(shell, "source_languages")
    shell.automatic.set_enabled(True)
    shell.translation.replace_text(shell.translation.source_document, "One")
    shell.translation._show_finished(JobResult("Один", Language.EN))
    assert heading.property("detected") == "English"
    _press(shell, Qt.Key.Key_A)
    assert not shell.translation.detected_code and heading.property("detected") == "English"
    assert not item(shell, "swap").isEnabled()
    shell.automatic._set_state("failed")
    assert not heading.property("detected")
    shell.automatic._set_state("")
    shell.clear_source()
    _press(shell, Qt.Key.Key_B)
    assert not heading.property("detected")


def test_heading_never_names_the_language_of_another_text(shell: Shell, qtbot: QtBot) -> None:
    heading, translation = item(shell, "source_languages"), shell.translation
    shell.automatic.set_enabled(True)

    def translated(detected: Language | None) -> None:
        translation.replace_text(translation.source_document, "One")
        translation._show_finished(JobResult("Один", detected))
        _press(shell, Qt.Key.Key_A)

    translated(Language.EN)
    assert heading.property("detected") == "English"
    # An answer without a language is newer than one with it.
    translated(None)
    assert not heading.property("detected")

    translated(Language.EN)
    entry = HistoryEntry(
        source_lang=Language.AUTO,
        target_lang=Language.UK,
        source_text="Привіт",
        target_text="Привіт",
        provider="dlx",
        id=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    translation.show_entry(entry)
    _press(shell, Qt.Key.Key_A)
    assert not heading.property("detected")

    translated(Language.EN)
    # Nothing is on its way after a cancelled translation.
    shell.automatic._drop()
    shell.automatic.changed.emit()
    assert shell.automatic.state == "outdated" and not heading.property("detected")


def test_smallest_sheet_has_room_for_the_switch_and_its_button(
    qapp: QApplication, shell: Shell, qtbot: QtBot
) -> None:
    with interface_language(qapp, "uk"):
        shell._engine.retranslate()
        QTest.qWait(50)
        drag(shell, "divider", -600)
        source = item(shell, "source_pane")
        qtbot.waitUntil(lambda: source.width() <= 303)
        assert source.width() >= 300
