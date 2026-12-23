"""Translate selected text through the QML popup, with the app around it and alone."""

import json
import re
import sys
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from time import monotonic
from unittest.mock import Mock

import pytest
import requests
import respx
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.conftest import FakeDLXFactory
from tests.ui.qml_view import click, item

from dlx_tray import app, config
from dlx_tray.config import Settings, UiLanguage
from dlx_tray.core.models import (
    Formality,
    Language,
    ProviderUnavailableError,
    RateLimitedError,
    TranslationError,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.base import Translator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.deeplx_process import DLXProcess
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui import shell as shell_module
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import TranslationWorker

if sys.platform == "win32":
    from dlx_tray.ui import _win32_hotkey as native

RunShell = Callable[[Settings, Callable[[Shell], None]], None]


def _popup(shell: Shell) -> QQuickWindow:
    assert shell._selection is not None
    return shell._selection.window


def _part(shell: Shell, name: str) -> QQuickItem:
    found = _popup(shell).findChild(QQuickItem, name)
    assert found is not None, name
    return found


def _press(shell: Shell, name: str) -> None:
    QTest.qWait(50)
    target = _part(shell, name)
    assert target.isVisible() and target.isEnabled(), name
    center = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
    QTest.mouseClick(
        _popup(shell), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center
    )


@pytest.fixture
def hotkey(monkeypatch: pytest.MonkeyPatch) -> SelectionHotkey:
    hotkey = SelectionHotkey()
    monkeypatch.setattr(app, "SelectionHotkey", lambda _window: hotkey)
    return hotkey


@pytest.fixture
def run_shell(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, vault: Mock
) -> RunShell:
    """Run the whole app with the QML window and check it from its event loop."""
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)

    def run(settings: Settings, check: Callable[[Shell], None]) -> None:
        windows: list[Shell] = []
        checked: list[bool] = []

        class StartupShell(Shell):
            def show(self) -> None:
                windows.append(self)
                super().show()

        monkeypatch.setattr(shell_module, "Shell", StartupShell)

        def check_and_close() -> None:
            shell = windows[0]
            try:
                check(shell)
                checked.append(True)
            finally:
                shell.files.unsaved = False
                shell.exit_application()

        QTimer.singleShot(0, check_and_close)
        # An app that never quits must fail instead of blocking the test run.
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(lambda: qapp.exit(2))
        timeout.start(30_000)
        with ExitStack() as stack:
            assert app._run_window(qapp, settings, stack, qml=True) == 0
        timeout.stop()
        assert checked

    return run


@pytest.fixture
def show(shell: Shell, qtbot: QtBot) -> Callable[..., SelectionController]:
    """Show the popup over the shell for a translator."""

    def show(
        translator: Translator | None,
        *,
        deadline: Callable[[], float] = lambda: 0.0,
        can_open_in_ai: bool = False,
        history: Callable[[], HistoryStore] | None = None,
    ) -> SelectionController:
        worker = None
        if translator is not None:
            job = TranslationJob(
                translator=translator, retry_policy=RetryPolicy(max_attempts=1), request_delay=0
            )
            worker = TranslationWorker(
                job, "Hello", Language.EN, Language.UK, Formality.DEFAULT, history
            )
        popup = SelectionController(
            worker,
            "Starting DLX…",
            shell,
            cooldown_deadline=deadline,
            can_open_in_ai=can_open_in_ai,
        )
        shell.show_selection(popup)
        return popup

    return show


class _Scripted:
    """A translator that calls the given function for every request."""

    name = "dlx"

    def __init__(self, answer: Callable[[], str]) -> None:
        self._answer = answer

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
    ) -> list[TranslationResult]:
        return [TranslationResult(self._answer(), Language.EN, self.name) for _ in texts]


def _failing(error: Exception) -> _Scripted:
    return _Scripted(Mock(side_effect=error))


def test_popup_translates_and_keeps_the_text_page(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    def check(shell: Shell) -> None:
        shell.translation.replace_text(shell.translation.source_document, "Main window draft")
        hotkey.selection_ready.emit("Text from another application")
        popup = shell._selection
        assert popup is not None and popup.window.isVisible()
        assert QGuiApplication.modalWindow() is popup.window
        assert not _part(shell, "selection_ai").isVisible()
        qtbot.waitUntil(lambda: popup.controller.tone == "done")
        text = "[UK] Text from another application"
        assert _part(shell, "selection_text").property("text") == text
        assert _part(shell, "selection_status").property("text") == "Translation complete."
        assert not _part(shell, "selection_problem").isVisible()
        _press(shell, "selection_copy")
        assert QGuiApplication.clipboard().text() == text
        # A second selection waits until this popup is closed.
        hotkey.selection_ready.emit("Another text")
        assert shell._selection is popup
        assert item(shell, "source_text").property("text") == "Main window draft"
        assert not item(shell, "result_text").property("text")
        assert HistoryStore(tmp_path / "history.sqlite3", 500).search("another application")
        _press(shell, "selection_close")
        qtbot.waitUntil(lambda: shell._selection is None)
        assert QGuiApplication.modalWindow() is None and not shell.is_closed
        hotkey.selection_ready.emit("Another text")
        qtbot.waitUntil(lambda: _part(shell, "selection_copy").isEnabled())
        assert _part(shell, "selection_text").property("text") == "[UK] Another text"

    with fake_dlx(["ok", "ok"]) as server:
        run_shell(
            Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token}),
            check,
        )


@pytest.mark.usefixtures("ai_available")
@pytest.mark.parametrize("size", [20, 800])
@pytest.mark.parametrize("step", ["ok", "429-retry-after-15", "503"])
def test_popup_in_ai_mode_uses_only_dlx(
    size: int,
    step: str,
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    respx_mock: respx.MockRouter,
    vault: Mock,
) -> None:
    cloud = respx_mock.post("https://cloud.example/v1/translate")
    official_send = Mock()
    monkeypatch.setattr(requests.Session, "send", official_send)
    vault.get_password.return_value = "fixture:fx"
    captured = "🌿" * size
    with fake_dlx([step]) as server:
        respx_mock.post(f"{server.url}/translate").pass_through()
        dlx = Mock(side_effect=lambda _texts, step: step)
        server.on_request = dlx
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        factory = Mock(return_value=process)
        monkeypatch.setattr(app, "DLXProcess", factory)

        def check(shell: Shell) -> None:
            assert not shell.ai_mode
            qtbot.waitUntil(lambda: process.start.called)
            shell.tools.set_ai_mode(True)
            shell.translation.replace_text(shell.translation.source_document, "Keep this draft")
            qtbot.waitUntil(lambda: shell._selection_status == "DLX ready")
            hotkey.selection_ready.emit(captured)
            assert shell._selection is not None
            popup = shell._selection.controller
            if step == "ok":
                qtbot.waitUntil(lambda: popup.tone == "done")
                text = _part(shell, "selection_text").property("text")
                assert text.replace("[UK] ", "") == captured
                assert dlx.call_count == (1 if size == 20 else 2)
            else:
                expected = (
                    "DLX is rate-limited." if step.startswith("429") else "DLX is unavailable."
                )
                problem = _part(shell, "selection_problem")
                qtbot.waitUntil(lambda: problem.property("text").startswith(expected))
                assert problem.isVisible()
                if step.startswith("429"):
                    assert re.search(r"Try again in (14|15) s", problem.property("text"))
            assert not cloud.called
            official_send.assert_not_called()
            assert shell.ai_mode
            assert item(shell, "source_text").property("text") == "Keep this draft"

        run_shell(
            Settings.model_validate(
                {
                    "dlx_mode": "official_only",
                    "cloud_url": "https://cloud.example",
                    "cloud_api_token": "token",
                    "dlx_concurrency": 1,
                    "retries": 0,
                }
            ),
            check,
        )
        factory.assert_called_once_with()
        process.stop.assert_called_once_with()


@pytest.mark.usefixtures("ai_available")
def test_open_in_ai_waits_for_translate(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    qtbot: QtBot,
    fake_dlx: FakeDLXFactory,
    respx_mock: respx.MockRouter,
) -> None:
    cloud = respx_mock.post("https://cloud.example/v1/translate").respond(
        json={"segments": [{"index": 0, "text": "AI result"}]}
    )
    with fake_dlx(["503", "ok"]) as server:
        respx_mock.post(f"{server.url}/translate").pass_through()

        def check(shell: Shell) -> None:
            click(shell, "nav_history")
            hotkey.selection_ready.emit("Selected source")
            _press(shell, "selection_ai")
            qtbot.waitUntil(lambda: shell.ai_mode)
            assert shell._selection is None and shell.philology_options.include_notes
            assert item(shell, "source_text").property("text") == "Selected source"
            assert not item(shell, "result_text").property("text")
            assert item(shell, "translate").hasActiveFocus() and not cloud.called
            QTest.keyClick(shell.window, Qt.Key.Key_Return)
            qtbot.waitUntil(lambda: item(shell, "result_text").property("text") == "AI result")

        run_shell(
            Settings.model_validate(
                {
                    "deeplx_url": server.url,
                    "deeplx_token": server.token,
                    "cloud_url": "https://cloud.example",
                    "cloud_api_token": "token",
                    "retries": 0,
                }
            ),
            check,
        )
    assert cloud.call_count == 1
    assert json.loads(cloud.calls.last.request.content)["include_notes"] is True


def test_popup_without_dlx_shows_why(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    show(None)
    problem = _part(shell, "selection_problem")
    assert problem.isVisible() and problem.property("text") == "Starting DLX…"
    for name in ("selection_text", "selection_copy", "selection_ai"):
        assert not _part(shell, name).isVisible()
    assert _part(shell, "selection_close").hasFocus()
    qtbot.waitUntil(_popup(shell).isActive)
    QTest.keyClick(_popup(shell), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: shell._selection is None)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "Report it from About → Copy diagnostics."),
        ("uk", "Про програму → Копіювати діагностику."),
    ],
)
def test_unexpected_failure_names_no_provider(
    qapp: QApplication,
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
    language: UiLanguage,
    expected: str,
) -> None:
    with interface_language(qapp, language):
        popup = show(_failing(RuntimeError("private detail")))
        qtbot.waitUntil(lambda: popup.tone == "problem")
        message = popup.message
    assert message.endswith(expected)
    assert not any(name in message for name in ("DLX", "DeepL", "AI", "private detail"))


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ProviderUnavailableError("down"), "DLX is unavailable. Check the connection"),
        (TranslationError("bad"), "DLX translation failed. Check Settings"),
        (RateLimitedError("slow"), "DLX was rate-limited. Try again."),
    ],
)
def test_failures_are_explained_once(
    show: Callable[..., SelectionController], qtbot: QtBot, error: Exception, message: str
) -> None:
    popup = show(_failing(error))
    said: list[str] = []
    popup.announced.connect(said.append)
    qtbot.waitUntil(lambda: popup._thread is None)
    assert popup.tone == "problem" and popup.message.startswith(message)
    assert said == [popup.message] and not popup.can_copy


def test_countdown_is_announced_only_at_its_start(
    show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    end = monotonic() + 30
    popup = show(_failing(RateLimitedError("slow")), deadline=lambda: end)
    said: list[str] = []
    popup.announced.connect(said.append)
    qtbot.waitUntil(lambda: popup._thread is None)
    end -= 10
    popup._cooldown_timer.timeout.emit()
    assert "20 s" in popup.message and len(said) == 1
    end = 0
    popup._cooldown_timer.timeout.emit()
    assert said[1:] == ["DLX was rate-limited. Try again."]
    assert not popup._cooldown_timer.isActive()


def test_a_failed_history_save_keeps_the_translation(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    popup = show(
        _Scripted(lambda: "Привіт"),
        history=Mock(side_effect=OSError("disk")),
    )
    qtbot.waitUntil(lambda: popup._thread is None)
    assert popup.message == "Translation complete. Could not save to history."
    assert _part(shell, "selection_problem").isVisible()
    assert _part(shell, "selection_text").property("text") == "Привіт" and popup.can_copy


def test_closing_waits_for_the_running_request(
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
) -> None:
    release = Event()

    def answer() -> str:
        release.wait(5)
        return "Late"

    popup = show(_Scripted(answer), can_open_in_ai=True)
    window = _popup(shell)
    # The text would have no place to go while the main window works or asks.
    shell._ask("Delete?", "Really?", "Delete", Mock())
    assert not _part(shell, "selection_ai").isEnabled()
    shell.answer_question(False, False)
    assert _part(shell, "selection_ai").isEnabled()
    try:
        assert not window.close()
        assert window.isVisible() and popup.message == "Cancelling…"
        assert not _part(shell, "selection_ai").isEnabled()
    finally:
        release.set()
    with qtbot.waitSignal(popup.finished) as finished:
        pass
    assert finished.args == [False]
    qtbot.waitUntil(lambda: shell._selection is None)


def test_exit_with_a_popup_over_a_question_stops_at_the_question(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    show(None)
    shell._ask("Delete?", "Really?", "Delete", Mock())
    shell.exit_application()
    qtbot.waitUntil(lambda: shell._selection is None)
    QTest.qWait(20)
    assert not shell.is_closed and shell.question
    # A later close is an ordinary one again.
    assert not shell._exit_requested


def test_popup_over_a_hidden_window_does_not_end_the_app(
    qapp: QApplication,
    shell: Shell,
    show: Callable[..., SelectionController],
) -> None:
    shell.window.setVisible(False)
    show(None)
    # Exit codes tell the timer from the end of the last window.
    QTimer.singleShot(50, lambda: _popup(shell).close())
    QTimer.singleShot(300, lambda: qapp.exit(7))
    assert qapp.exec() == 7
    assert shell._selection is None and not shell.is_closed


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook")
def test_open_questions_pause_the_shortcut(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot
) -> None:
    def check(shell: Shell) -> None:
        hook = native.KeyboardHook("Ctrl+Shift+Y", Mock(), lambda: 0)
        hotkey._hook = hook
        shell._ask("Delete?", "Really?", "Delete", Mock())
        assert hook._paused and hotkey._is_blocked()
        hotkey.selection_ready.emit("Selected")
        assert shell._selection is None
        shell.answer_question(False, False)
        assert not hook._paused and not hotkey._is_blocked()
        hotkey.selection_ready.emit("Selected")
        assert hook._paused
        _press(shell, "selection_close")
        qtbot.waitUntil(lambda: not hook._paused)
        hotkey._hook = None

    run_shell(Settings(dlx_mode="official_only", selection_hotkey=""), check)


def test_no_popup_opens_while_the_app_closes(
    run_shell: RunShell, hotkey: SelectionHotkey, fake_dlx: FakeDLXFactory, qtbot: QtBot
) -> None:
    started, release = Event(), Event()

    def answer(_texts: list[str], step: str) -> str:
        started.set()
        assert release.wait(5)
        return step

    def check(shell: Shell) -> None:
        shell.translation.replace_text(shell.translation.source_document, "Text")
        click(shell, "translate")
        try:
            qtbot.waitUntil(started.is_set)
            assert not shell.window.close()
            hotkey.selection_ready.emit("Selection")
            assert shell._selection is None
        finally:
            release.set()
        qtbot.waitUntil(lambda: shell.is_closed)

    with fake_dlx(["ok"]) as server:
        server.on_request = answer
        run_shell(
            Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token}),
            check,
        )


@pytest.mark.parametrize("visible", [True, False])
def test_a_delayed_close_finishes_the_popup_first(
    qapp: QApplication,
    shell: Shell,
    show: Callable[..., SelectionController],
    visible: bool,
) -> None:
    release = Event()

    def answer() -> str:
        release.wait(5)
        return "Late"

    popup = show(_Scripted(answer))
    shell.window.setVisible(visible)
    order: list[str] = []
    popup.finished.connect(lambda: order.append("popup"))
    shell.closed.connect(lambda: order.append("window"))
    shell._exit_requested = True
    # The end of a cancelled translation closes the window like this.
    QTimer.singleShot(0, shell._close_again)
    QTimer.singleShot(50, release.set)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: qapp.exit(2))
    timeout.start(4000)
    try:
        assert qapp.exec() == 0
    finally:
        release.set()
        timeout.stop()
    assert order == ["popup", "window"] and shell.is_closed


@pytest.mark.usefixtures("ai_available")
def test_open_in_ai_asks_about_edited_settings_and_keeps_the_file(shell: Shell) -> None:
    shell.translation.replace_text(shell.translation.source_document, "Draft")
    shell.files.unsaved = True
    click(shell, "nav_settings")
    shell.settings.edit("retries", 1)
    shell.open_selection_in_ai("Selected source")
    assert shell.question["title"] == "Discard changes?"
    shell.answer_question(False, False)
    assert not shell.ai_mode and shell.settings.dirty
    assert item(shell, "source_text").property("text") == "Draft"

    shell.open_selection_in_ai("Selected source")
    shell.answer_question(True, False)
    assert shell.ai_mode and not shell.settings.dirty
    assert item(shell, "source_text").property("text") == "Selected source"
    # The file has its own page, so nothing has to be discarded.
    assert shell.files.unsaved and not shell.question
    shell.files.unsaved = False


def test_a_question_during_the_cancellation_ends_the_close(
    shell: Shell, qtbot: QtBot, fake_dlx: FakeDLXFactory
) -> None:
    started, release = Event(), Event()

    def answer(_texts: list[str], step: str) -> str:
        started.set()
        assert release.wait(5)
        return step

    with fake_dlx(["ok", "ok"]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = answer
        shell.set_dlx_connection("", TranslationJob(translator=translator, request_delay=0))
        shell.translation.replace_text(shell.translation.source_document, "Text")
        click(shell, "translate")
        try:
            qtbot.waitUntil(started.is_set)
            click(shell, "nav_settings")
            shell.settings.edit("retries", 1)
            assert not shell.window.close()
            assert shell.is_closing
            click(shell, "nav_text")
            assert shell.question["title"] == "Discard changes?"
        finally:
            release.set()
        qtbot.waitUntil(lambda: not shell.is_busy)
        shell.answer_question(False, False)
        assert not shell.is_closing
        # A later translation must not close the window.
        shell.settings.discard()
        shell.translate()
        qtbot.waitUntil(lambda: not shell.is_busy)
        QTest.qWait(50)
        assert shell.window.isVisible() and not shell.is_closed


def test_a_close_right_after_the_popup_is_not_lost(
    shell: Shell, qtbot: QtBot, show: Callable[..., SelectionController]
) -> None:
    popup = show(_Scripted(lambda: "Done"))
    qtbot.waitUntil(lambda: popup.can_copy)
    popup.close()
    # The shell has not removed the popup yet.
    assert shell._selection is not None
    assert not shell.window.close()
    qtbot.waitUntil(lambda: shell.is_closed)
