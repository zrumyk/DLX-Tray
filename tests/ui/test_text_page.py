"""Translate a text on the QML page with a scripted DLX server."""

from collections.abc import Callable
from time import perf_counter

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory
from tests.ui.qml_view import click, item

from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text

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
        assert item(shell, "counter").property("text") == "7 characters · 1 chunks"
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
    data = QMimeData()
    data.setText("dropped")
    position = source.mapToScene(QPointF(30, 30))
    action, button = Qt.DropAction.CopyAction, Qt.MouseButton.LeftButton
    plain = Qt.KeyboardModifier.NoModifier
    enter = QDragEnterEvent(position, action, data, button, plain)
    QApplication.sendEvent(shell.window, enter)
    drop = QDropEvent(position, action, data, button, plain)
    QApplication.sendEvent(shell.window, drop)
    assert _source(shell) == "dropped"

    click(shell, "source_text", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: item(shell, "select_all").isVisible())
    assert not item(shell, "cut").isEnabled()
    click(shell, "select_all")
    qtbot.waitUntil(lambda: not item(shell, "select_all").isVisible())
    assert source.property("selectedText") == "dropped"

    source.forceActiveFocus()
    _press(shell, Qt.Key.Key_Tab)
    assert _source(shell) == "dropped"
    assert item(shell, "translate").hasActiveFocus()
    _press(shell, Qt.Key.Key_Tab)
    assert item(shell, "result_text").hasActiveFocus()
    _press(shell, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    _press(shell, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert source.hasActiveFocus()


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
