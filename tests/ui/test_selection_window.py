"""Translate selected text through the QML popup, with the app around it and alone."""

import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Event, Timer
from time import monotonic
from unittest.mock import Mock

import pytest
import requests
import respx
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, QSizeF, Qt, QTimer
from PySide6.QtGui import QAccessible, QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.conftest import FakeDLXFactory
from tests.fakes.fake_gemini import gemini_answer, gemini_client, gemini_input, gemini_route
from tests.ui.conftest import RunShell
from tests.ui.qml_view import click, item

from dlx_tray import app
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
from dlx_tray.providers.gemini_usage import GeminiLimits
from dlx_tray.services.deeplx_process import DLXProcess
from dlx_tray.services.history import HistoryStore, SavedStore
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.selection_window import beside, inside, list_place
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.text_insertion import Insertion
from dlx_tray.ui.workers import SelectionWorker

if sys.platform == "win32":
    from dlx_tray.ui import _win32_hotkey as native


def _popup(shell: Shell) -> QQuickWindow:
    assert shell.popup.view is not None
    return shell.popup.view.window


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
def show(shell: Shell, qtbot: QtBot) -> Callable[..., SelectionController]:
    """Show the popup over the shell for a translator."""

    def show(
        translator: Translator | None,
        *,
        deadline: Callable[[], float] = lambda: 0.0,
        can_open_in_ai: bool = False,
        dlx_comes_back: Callable[[], bool] = lambda: False,
        history: Callable[[], HistoryStore] | None = None,
        text: str = "Hello",
        own: Language | None = None,
        second: Language | None = None,
    ) -> SelectionController:
        def make_worker(
            text: str, target: Language, second: Language | None
        ) -> SelectionWorker | None:
            if translator is None:
                return None
            job = TranslationJob(
                translator=translator, retry_policy=RetryPolicy(max_attempts=1), request_delay=0
            )
            return SelectionWorker(job, text, target, second, history)

        popup = SelectionController(
            make_worker,
            lambda: "Starting DLX…",
            shell.target_languages,
            shell,
            saved=shell.saved,
            page_language=lambda: shell.translation.target_language,
            cooldown_deadline=deadline,
            can_open_in_ai=lambda: can_open_in_ai,
            dlx_comes_back=dlx_comes_back,
        )
        assert popup.translate(text, own, second)
        shell.popup.show(popup)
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
        hotkey.selection_ready.emit("Text from another application", None)
        popup = shell.popup.view
        assert popup is not None and popup.window.isVisible()
        # The main window stays usable.
        assert QGuiApplication.modalWindow() is None and not shell.dialog_open
        assert not _part(shell, "selection_ai").isVisible()
        qtbot.waitUntil(lambda: popup.controller.tone == "done")
        text = "[UK] Text from another application"
        assert _part(shell, "selection_text").property("text") == text
        assert popup.controller.message == "Translation complete."
        assert not _part(shell, "selection_status").isVisible()
        assert not _part(shell, "selection_problem").isVisible()
        _press(shell, "selection_copy")
        assert QGuiApplication.clipboard().text() == text
        # A second selection takes the place of the first one.
        shell.window.requestActivate()
        qtbot.waitUntil(shell.window.isActive)
        place = popup.window.position()
        hotkey.selection_ready.emit("Another text", None)
        assert shell.popup.view is popup and not popup.controller.can_copy
        qtbot.waitUntil(lambda: popup.controller.tone == "done")
        assert _part(shell, "selection_text").property("text") == "[UK] Another text"
        assert popup.window.position() == place
        # In the popup itself the shortcut only copies.
        qtbot.waitUntil(popup.window.isActive)
        hotkey.selection_ready.emit("A part of the translation", None)
        assert popup.controller.text == "Another text"
        assert item(shell, "source_text").property("text") == "Main window draft"
        assert not item(shell, "result_text").property("text")
        assert HistoryStore(tmp_path / "history.sqlite3", 500).search("another application")
        _press(shell, "selection_close")
        qtbot.waitUntil(lambda: shell.popup.view is None)
        assert not shell.is_closed
        hotkey.selection_ready.emit("A third text", None)
        qtbot.waitUntil(lambda: _part(shell, "selection_copy").isEnabled())
        assert _part(shell, "selection_text").property("text") == "[UK] A third text"

    with fake_dlx(["ok", "ok", "ok"]) as server:
        run_shell(
            Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token}),
            check,
        )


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
    cloud = gemini_route(respx_mock, "translate")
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
            qtbot.waitUntil(lambda: shell.tray.selection_status == "DLX ready")
            hotkey.selection_ready.emit(captured, None)
            assert shell.popup.view is not None
            popup = shell.popup.view.controller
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
                    "gemini_paid_key": "token",
                    "dlx_concurrency": 1,
                    "retries": 0,
                }
            ),
            check,
        )
        factory.assert_called_once_with()
        process.stop.assert_called_once_with()


def test_open_in_ai_waits_for_translate(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    qtbot: QtBot,
    fake_dlx: FakeDLXFactory,
    respx_mock: respx.MockRouter,
) -> None:
    cloud = gemini_route(respx_mock, "translate").mock(
        return_value=gemini_answer({"segments": [{"index": 0, "text": "AI result"}]})
    )
    with fake_dlx(["503", "ok"]) as server:
        respx_mock.post(f"{server.url}/translate").pass_through()

        def check(shell: Shell) -> None:
            click(shell, "nav_history")
            hotkey.selection_ready.emit("Selected source", None)
            _press(shell, "selection_ai")
            qtbot.waitUntil(lambda: shell.ai_mode)
            assert shell.popup.view is None and not shell.tools.include_notes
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
                    "gemini_paid_key": "token",
                    "retries": 0,
                }
            ),
            check,
        )
    assert cloud.call_count == 1
    assert gemini_input(cloud)["include_notes"] is False


def test_popup_without_dlx_shows_why(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    show(None)
    problem = _part(shell, "selection_problem")
    assert problem.isVisible() and problem.property("text") == "Starting DLX…"
    assert _part(shell, "selection_retry").isEnabled()
    for name in ("selection_text", "selection_copy", "selection_ai"):
        assert not _part(shell, name).isVisible()
    assert _part(shell, "selection_close").hasFocus()
    qtbot.waitUntil(_popup(shell).isActive)
    QTest.keyClick(_popup(shell), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: shell.popup.view is None)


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
    qtbot.waitUntil(lambda: shell.popup.view is None)


def test_exit_with_a_popup_over_a_question_stops_at_the_question(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    show(None)
    shell._ask("Delete?", "Really?", "Delete", Mock())
    shell.exit_application()
    qtbot.waitUntil(lambda: shell.popup.view is None)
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
    assert shell.popup.view is None and not shell.is_closed


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook")
def test_open_questions_pause_the_shortcut(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot
) -> None:
    def check(shell: Shell) -> None:
        hook = native.KeyboardHook("Ctrl+Shift+Y", Mock(), lambda: 0)
        hotkey._hook = hook
        shell._ask("Delete?", "Really?", "Delete", Mock())
        assert hook._paused and hotkey._is_blocked()
        hotkey.selection_ready.emit("Selected", None)
        assert shell.popup.view is None
        shell.answer_question(False, False)
        assert not hook._paused and not hotkey._is_blocked()
        hotkey.selection_ready.emit("Selected", None)
        assert shell.popup.view is not None and not hook._paused
        shell._ask("Delete?", "Really?", "Delete", Mock())
        assert hook._paused
        shell.answer_question(False, False)
        assert not hook._paused
        _press(shell, "selection_close")
        qtbot.waitUntil(lambda: shell.popup.view is None)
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
            hotkey.selection_ready.emit("Selection", None)
            assert shell.popup.view is None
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
    assert shell.popup.view is not None
    assert not shell.window.close()
    qtbot.waitUntil(lambda: shell.is_closed)


class _Languages:
    """Translate from a language that is found, and keep a text that is already in the target."""

    name = "dlx"

    def __init__(self, detected: Language | None) -> None:
        self.detected = detected
        self.targets: list[Language] = []

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
    ) -> list[TranslationResult]:
        assert source is Language.AUTO
        self.targets.append(target)
        same = self.detected is None and len(self.targets) == 1
        return [
            TranslationResult(text if same else f"[{target}] {text}", self.detected, self.name)
            for text in texts
        ]


@pytest.mark.parametrize("detected", [Language.UK, None])
def test_a_text_in_the_target_language_goes_to_the_second_one(
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
    tmp_path: Path,
    detected: Language | None,
) -> None:
    store = HistoryStore(tmp_path / "popup.sqlite3", 10)
    translator = _Languages(detected)
    popup = show(translator, text="Гавань", history=lambda: store)
    own, chosen = Mock(), Mock()
    popup.own_chosen.connect(own)
    popup.second_chosen.connect(chosen)
    qtbot.waitUntil(lambda: popup._thread is None)
    assert translator.targets == [Language.UK, Language.EN_US]
    assert popup.target_code == "EN-US" and popup.is_redirected
    assert _part(shell, "selection_redirected").isVisible()
    assert _part(shell, "selection_text").property("text") == "[EN-US] Гавань"
    # The request that only found the language is no translation.
    (entry,) = store.list()
    assert entry.target_lang is Language.EN_US

    popup.choose_language("DE")
    qtbot.waitUntil(lambda: popup._thread is None)
    chosen.assert_called_once_with(Language.DE)
    assert translator.targets[2:] == [Language.DE] and popup.is_redirected
    # The first target is no second language.
    popup.choose_language("UK")
    qtbot.waitUntil(lambda: popup._thread is None)
    assert translator.targets[3:] == [Language.UK] and not popup.is_redirected
    chosen.assert_called_once()
    # The text is still one in the target language, so this is the second one again.
    popup.choose_language("FR")
    qtbot.waitUntil(lambda: popup._thread is None)
    assert chosen.call_args.args == (Language.FR,)
    del translator.targets[4:]
    # No choice gave the popup a language of its own.
    own.assert_not_called()
    assert not popup.has_own_language
    assert popup.translate("Порт", None, Language.DE)
    qtbot.waitUntil(lambda: popup._thread is None)
    assert translator.targets[4:] == ([Language.UK, Language.DE] if detected else [Language.UK])


def test_a_chosen_language_becomes_the_one_of_the_popup(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    translator = _Languages(Language.EN)
    popup = show(translator)
    own, second = Mock(), Mock()
    popup.own_chosen.connect(own)
    popup.second_chosen.connect(second)
    qtbot.waitUntil(lambda: popup._thread is None)
    # The font of the tests can be wider than the one of Windows.
    sources = [_part(shell, name) for name in ("selection_source", "selection_source_below")]
    texts = [part.property("text") for part in sources if part.isVisible()]
    assert "Detected: English" in texts
    assert not _part(shell, "selection_redirected").isVisible()
    assert not _part(shell, "selection_follow").isVisible()
    popup.choose_language("UK")
    assert popup._thread is None
    own.assert_not_called()
    # English into English is what the user asked for now.
    popup.choose_language("EN-GB")
    qtbot.waitUntil(lambda: popup._thread is None)
    assert translator.targets == [Language.UK, Language.EN_GB]
    assert _part(shell, "selection_text").property("text") == "[EN-GB] Hello"
    own.assert_called_once_with(Language.EN_GB)
    second.assert_not_called()
    assert _part(shell, "selection_follow").isVisible()
    assert shell.selected_languages[1] is Language.UK
    # The next text follows the rule of the second language again.
    assert popup.translate("Harbour", Language.EN_GB, None)
    qtbot.waitUntil(lambda: popup._thread is None)
    assert translator.targets[2:] == [Language.EN_GB, Language.UK]
    # Now a choice changes the second language and not the one of the popup.
    popup.choose_language("DE")
    qtbot.waitUntil(lambda: popup._thread is None)
    second.assert_called_once_with(Language.DE)
    own.assert_called_once()
    assert popup.has_own_language and popup.is_redirected


@pytest.mark.parametrize("by_key", [True, False])
def test_the_arrow_brings_the_language_of_the_text_page_back(
    by_key: bool, shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    translator = _Languages(Language.UK)
    # The own language is also the second one, which counts again without it.
    popup = show(translator, text="Гавань", own=Language.DE, second=Language.DE)
    own = Mock()
    popup.own_chosen.connect(own)
    qtbot.waitUntil(lambda: popup.tone == "done")
    assert translator.targets == [Language.DE]
    arrow = _part(shell, "selection_follow")
    hint = "Back to the language of the Text page: {}"
    assert arrow.property("hint") == hint.format("Ukrainian")
    # The open popup keeps its translation when the page gets another language.
    shell.translation.choose_target("PL")
    assert arrow.property("hint") == hint.format("Polish")
    shell.translation.choose_target("UK")
    assert translator.targets == [Language.DE]
    if by_key:
        arrow.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        qtbot.waitUntil(_popup(shell).isActive)
        QTest.keyClick(_popup(shell), Qt.Key.Key_Return)
    else:
        _press(shell, "selection_follow")
    own.assert_called_once_with(None)
    qtbot.waitUntil(lambda: popup.tone == "done")
    assert translator.targets == [Language.DE, Language.UK, Language.DE]
    assert popup.is_redirected and not popup.has_own_language
    assert not arrow.isVisible() and not arrow.hasActiveFocus()
    assert _part(shell, "selection_text").hasActiveFocus()
    popup.follow_page()
    own.assert_called_once()


def test_the_arrow_sends_nothing_for_the_same_language(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    translator = _Languages(Language.EN)
    # The user has chosen the language that the page has too, and it stays when the page changes.
    popup = show(translator, own=Language.UK)
    qtbot.waitUntil(lambda: popup._thread is None)
    _press(shell, "selection_follow")
    assert not popup.has_own_language and popup.tone == "done"
    assert translator.targets == [Language.UK]
    assert _part(shell, "selection_text").hasActiveFocus()


def test_the_focus_waits_for_the_text_after_the_arrow(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    release = Event()

    def answer() -> str:
        assert release.wait(5)
        return "Done"

    popup = show(_Scripted(answer), own=Language.UK)
    try:
        _press(shell, "selection_follow")
        assert not popup.has_own_language and popup.tone == "wait"
    finally:
        release.set()
    qtbot.waitUntil(lambda: popup.tone == "done")
    assert _part(shell, "selection_text").hasActiveFocus()


def test_the_arrow_gives_the_waiting_text_the_language_of_the_page(
    shell: Shell, show: Callable[..., SelectionController]
) -> None:
    popup = show(None, dlx_comes_back=lambda: True, own=Language.DE)
    _press(shell, "selection_follow")
    assert popup.target_code == "UK" and popup.tone == "wait"
    popup.choose_language("PL")
    popup.close()
    popup.follow_page()
    assert popup.has_own_language


def test_the_narrowest_head_has_room_for_every_part(
    show: Callable[..., SelectionController], shell: Shell, qtbot: QtBot
) -> None:
    popup = show(_Languages(Language.EN), own=Language.PT_BR)
    qtbot.waitUntil(lambda: popup._thread is None)
    window = _popup(shell)
    window.setWidth(420)
    QTest.qWait(50)
    names = (
        "selection_target",
        "selection_follow",
        "selection_source",
        "selection_star",
        "selection_close",
    )
    parts = [_part(shell, name) for name in names]
    ends = [part.mapToScene(QPointF(part.width(), 0)).x() for part in parts]
    starts = [part.mapToScene(QPointF(0, 0)).x() for part in parts]
    assert all(end <= start for end, start in zip(ends, starts[1:], strict=False))
    assert starts[0] >= 0 and ends[-1] <= 420
    # What does not fit there goes into a line of its own.
    below = _part(shell, "selection_source_below")
    assert below.isVisible() and below.property("text") == "Detected: English"
    assert not parts[2].property("text")
    window.setWidth(1000)
    qtbot.waitUntil(lambda: not below.isVisible())
    assert parts[2].property("text") == "Detected: English"


@pytest.mark.parametrize(
    ("target", "changed", "targets"),
    [
        (Language.ZH_HANT, True, 1),
        (Language.ZH_HANT, False, 2),
        (Language.EN_GB, True, 2),
    ],
)
def test_a_text_can_need_another_script_of_its_language(
    target: Language, changed: bool, targets: int
) -> None:
    asked: list[Language] = []

    class Script(_Languages):
        def translate(
            self,
            texts: Sequence[str],
            source: Language,
            target: Language,
            formality: Formality = Formality.DEFAULT,
        ) -> list[TranslationResult]:
            asked.append(target)
            answer = "changed" if changed else texts[0]
            return [TranslationResult(answer, self.detected, self.name)]

    job = TranslationJob(translator=Script(target.base), request_delay=0)
    SelectionWorker(job, "text", target, Language.UK).run()
    assert len(asked) == targets


def test_a_new_text_waits_for_the_running_request(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    started, release = Event(), Event()
    asked: list[str] = []

    class Slow(_Languages):
        def translate(
            self,
            texts: Sequence[str],
            source: Language,
            target: Language,
            formality: Formality = Formality.DEFAULT,
        ) -> list[TranslationResult]:
            asked.extend(texts)
            started.set()
            assert release.wait(5)
            return super().translate(texts, source, target, formality)

    popup = show(Slow(Language.EN))
    try:
        qtbot.waitUntil(started.is_set)
        assert popup.translate("Second", None, None)
        assert popup.translate("Third", None, None)
        assert popup.tone == "wait" and asked == ["Hello"]
    finally:
        release.set()
    qtbot.waitUntil(lambda: popup.tone == "done")
    # Only the last text is translated.
    assert asked == ["Hello", "Third"]
    assert _part(shell, "selection_text").property("text") == "[UK] Third"


def test_a_waiting_popup_shows_what_it_waits_for(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    popup = show(None, dlx_comes_back=lambda: True, can_open_in_ai=True)
    assert popup.tone == "wait" and popup.is_running and not popup.has_failed
    status = _part(shell, "selection_status")
    assert status.isVisible()
    assert status.property("text") == "Waiting for DLX. The translation starts when it is ready."
    assert not _part(shell, "selection_problem").isVisible()
    assert not _part(shell, "selection_retry").isVisible()
    announced = Mock()
    popup.announced.connect(announced)
    # Another state of DLX that still means waiting.
    popup.service_changed()
    assert popup.tone == "wait"
    announced.assert_not_called()
    assert _part(shell, "selection_ai").isEnabled()
    qtbot.waitUntil(_popup(shell).isActive)
    QTest.keyClick(_popup(shell), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: shell.popup.view is None)


def test_a_failed_text_can_be_tried_again(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    end = monotonic() + 30
    answers = Mock(side_effect=[RateLimitedError("slow"), "Привіт"])
    popup = show(_Scripted(answers), deadline=lambda: end)
    qtbot.waitUntil(lambda: popup._thread is None)
    assert popup.has_failed and not _part(shell, "selection_retry").isEnabled()
    popup.retry()
    assert answers.call_count == 1
    end = 0
    popup._cooldown_timer.timeout.emit()
    _press(shell, "selection_retry")
    qtbot.waitUntil(lambda: popup.tone == "done")
    assert _part(shell, "selection_text").property("text") == "Привіт"
    assert not _part(shell, "selection_retry").isVisible()


def test_a_closing_popup_takes_no_other_text(
    show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    release = Event()

    def answer() -> str:
        release.wait(5)
        return "Late"

    popup = show(_Scripted(answer))
    popup.close()
    try:
        assert not popup.translate("Another", None, None)
        popup.choose_language("DE")
        assert popup.text == "Hello" and popup.target_code == "UK"
    finally:
        release.set()
    with qtbot.waitSignal(popup.finished):
        pass


AREA = QRect(-1920, 40, 1920, 1000)


@pytest.mark.parametrize(
    ("pointer", "place"),
    [
        # In the middle, at each edge and in the corners of a monitor on the left.
        (QPoint(-1000, 300), QPoint(-988, 320)),
        (QPoint(-10, 300), QPoint(-482, 320)),
        (QPoint(-1000, 1030), QPoint(-988, 818)),
        (QPoint(-1, 1039), QPoint(-473, 827)),
        (QPoint(-1920, 40), QPoint(-1908, 60)),
        (QPoint(-1920, 1039), QPoint(-1908, 827)),
        # The pointer can stand over the taskbar.
        (QPoint(-1000, 1070), QPoint(-988, 840)),
    ],
)
def test_the_popup_stands_beside_the_pointer(pointer: QPoint, place: QPoint) -> None:
    size = QSize(460, 200)
    assert beside(pointer, size, AREA) == place
    assert AREA.contains(QRect(place, size))


def test_a_growing_popup_keeps_its_side() -> None:
    pointer = QPoint(-1000, 700)
    small, large = QSize(460, 150), QSize(460, 420)
    assert beside(pointer, small, AREA, 420) == QPoint(-988, 538)
    assert beside(pointer, large, AREA, 420) == QPoint(-988, 268)
    # Without enough room on both sides the larger one counts.
    low = QRect(0, 0, 1920, 500)
    assert beside(QPoint(100, 100), small, low, 420) == QPoint(112, 120)


def test_a_window_larger_than_the_screen_shows_its_start() -> None:
    assert inside(QPoint(5, 5), QSize(3000, 2000), AREA) == AREA.topLeft()


def test_the_popup_grows_with_its_text_and_stays_on_the_screen(
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    popup = show(_Scripted(lambda: "One line"))
    qtbot.waitUntil(lambda: popup._thread is None)
    window = _popup(shell)
    short = window.height()
    popup.document.setPlainText("A line of a long text\n" * 60)
    popup.changed.emit()
    qtbot.waitUntil(lambda: window.height() == 420)
    assert short < 250
    assert window.screen().availableGeometry().contains(window.geometry())
    # A size that the user chose stays.
    assert shell.popup.view is not None
    monkeypatch.setattr(QQuickWindow, "startSystemResize", Mock())
    shell.popup.view.resize(Qt.Edge.BottomEdge.value)
    popup.document.setPlainText("Short")
    # A click without a movement changes nothing.
    qtbot.waitUntil(lambda: window.height() < 250)
    popup.document.setPlainText("A line of a long text\n" * 60)
    qtbot.waitUntil(lambda: window.height() == 420)
    shell.popup.view.resize(Qt.Edge.BottomEdge.value)
    window.setHeight(300)
    popup.document.setPlainText("A line of a long text\n" * 60)
    QTest.qWait(30)
    assert window.height() == 300


def test_the_main_window_works_beside_the_popup(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    show(_Scripted(lambda: "Done"))
    click(shell, "nav_history")
    assert item(shell, "nav_history").property("checked") is not False
    shell.restore_from_tray()
    qtbot.waitUntil(shell.window.isActive)
    assert _popup(shell).isVisible()


def test_the_second_language_is_chosen_in_the_popup_and_kept(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    targets: list[str] = []

    def check(shell: Shell) -> None:
        hotkey.selection_ready.emit("Гавань", None)
        assert shell.popup.view is not None
        popup = shell.popup.view.controller
        qtbot.waitUntil(lambda: popup._thread is None)
        targets.append(popup.target_code)
        picker = _part(shell, "selection_target")
        picker.forceActiveFocus()
        QTest.keyClick(_popup(shell), Qt.Key.Key_Down)
        qtbot.waitUntil(lambda: popup.tone == "done" and popup.target_code != "EN-US")
        # The list keeps the focus, so that the keys can go on.
        assert picker.hasActiveFocus()
        chosen = popup.target_code
        saved = (tmp_path / "settings.json").read_text(encoding="utf-8")
        assert f'"second_lang": "{chosen}"' in saved
        shell.window.requestActivate()
        qtbot.waitUntil(shell.window.isActive)
        hotkey.selection_ready.emit("Порт", None)
        qtbot.waitUntil(lambda: popup.tone == "done")
        assert popup.target_code == chosen and popup.is_redirected

    with fake_dlx(["ok"] * 5) as server:
        server.detected = "UK"
        run_shell(
            Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token}),
            check,
        )


def test_the_language_of_the_popup_survives_a_restart(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"

    def saved() -> Language | None:
        return Settings.load(path, env_file=None).popup_lang

    def translate(shell: Shell, text: str) -> SelectionController:
        if shell.popup.view is not None:
            shell.window.requestActivate()
            qtbot.waitUntil(shell.window.isActive)
        hotkey.selection_ready.emit(text, None)
        assert shell.popup.view is not None
        popup = shell.popup.view.controller
        qtbot.waitUntil(lambda: popup.tone == "done")
        return popup

    def first(shell: Shell) -> None:
        assert translate(shell, "One").target_code == "UK"
        shell.translation.choose_target("PL")
        # Without a choice the popup follows the page.
        popup = translate(shell, "Two")
        assert popup.target_code == "PL" and not popup.has_own_language
        popup.choose_language("DE")
        assert saved() is Language.DE
        assert translate(shell, "Three").target_code == "DE"
        assert shell.selected_languages[1] is Language.PL

    def second(shell: Shell) -> None:
        popup = translate(shell, "Four")
        assert popup.target_code == "DE" and popup.has_own_language
        popup.follow_page()
        assert saved() is None
        assert translate(shell, "Five").target_code == "UK"

    with fake_dlx(["ok"] * 8) as server:
        server.detected = "EN"
        values = {"deeplx_url": server.url, "deeplx_token": server.token}
        run_shell(Settings.model_validate(values), first)
        run_shell(Settings.model_validate(values | {"popup_lang": saved()}), second)
    assert saved() is None


def test_the_popup_opens_beside_the_pointer(
    shell: Shell, show: Callable[..., SelectionController], monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer = shell.window.screen().availableGeometry().topLeft() + QPoint(100, 90)
    monkeypatch.setattr("dlx_tray.ui.selection_window.QCursor.pos", lambda: pointer)
    show(_Scripted(lambda: "Done"))
    assert _popup(shell).position() == pointer + QPoint(12, 20)


def test_a_moved_popup_stays_where_it_is(
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    move, resize = Mock(), Mock()
    monkeypatch.setattr(QQuickWindow, "startSystemMove", move)
    monkeypatch.setattr(QQuickWindow, "startSystemResize", resize)
    popup = show(_Scripted(lambda: "Done"))
    qtbot.waitUntil(lambda: popup._thread is None)
    window = _popup(shell)
    QTest.mousePress(window, Qt.MouseButton.LeftButton, pos=QPoint(300, 4))
    # The upper edge lies over the first row.
    resize.assert_called_once_with(Qt.Edge.TopEdge)
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, pos=QPoint(300, 4))
    QTest.mousePress(window, Qt.MouseButton.LeftButton, pos=QPoint(300, 20))
    for step in range(1, 6):
        QTest.mouseMove(window, QPoint(300 + 8 * step, 20))
        QTest.qWait(5)
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, pos=QPoint(340, 20))
    move.assert_called_once_with()
    place = window.screen().availableGeometry().topLeft() + QPoint(40, 50)
    window.setPosition(place)
    popup.document.setPlainText("More\n" * 6)
    qtbot.waitUntil(lambda: window.height() > 200)
    assert window.position() == place


def test_the_end_of_the_app_waits_for_the_popup(
    show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    started, release, ended = Event(), Event(), Event()

    def answer() -> str:
        started.set()
        release.wait(5)
        ended.set()
        return "Late"

    popup = show(_Scripted(answer))
    qtbot.waitUntil(started.is_set)
    Timer(0.1, release.set).start()
    popup.stop_workers()
    assert ended.is_set() and popup._thread is not None and popup._thread.isFinished()


def test_the_whole_list_of_languages_can_be_reached(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    popup = show(_Scripted(lambda: "Done"))
    qtbot.waitUntil(lambda: popup._thread is None)
    choices = _popup(shell).findChild(QObject, "selection_languages")
    assert choices is not None
    context = qmlContext(choices)
    assert context is not None
    assert QQmlExpression(context, choices, "popupType === Popup.Window").evaluate()[0]
    if QGuiApplication.platformName() == "offscreen":
        # It shows no such windows.
        return
    _part(shell, "selection_target").forceActiveFocus()
    QTest.keyClick(_popup(shell), Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: choices.property("opened"))
    view = choices.property("contentItem")
    # The list has a window of its own, which is high enough for it.
    assert view.window() is not _popup(shell)
    assert view.window().height() >= view.height() > _popup(shell).height()
    QTest.keyClick(view.window(), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not choices.property("opened"))
    assert _popup(shell).isVisible() and popup._close_result is None
    # Near the lower edge it opens upwards.
    area = _popup(shell).screen().availableGeometry()
    _popup(shell).setY(area.bottom() - _popup(shell).height())
    QTest.keyClick(_popup(shell), Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: choices.property("opened"))
    assert area.contains(view.window().geometry())


@pytest.mark.parametrize(
    ("control", "place"),
    [
        ((100, 138), (140, 380)),
        # Above the control near the lower edge, and where there is more room.
        ((900, 938), (518, 380)),
        ((640, 678), (258, 380)),
    ],
)
def test_the_list_of_languages_stays_on_the_screen(
    control: tuple[int, int], place: tuple[int, int]
) -> None:
    assert list_place(*control, AREA) == place
    small = QRect(0, 0, 800, 600)
    for upper in range(0, 560, 20):
        top, height = list_place(upper, upper + 38, small)
        assert top >= 0 and top + height <= 600 and height >= 200


def test_the_buttons_fit_the_narrowest_popup(
    qapp: QApplication,
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
) -> None:
    with interface_language(qapp, "uk"):
        popup = show(_failing(TranslationError("bad")), can_open_in_ai=True)
        qtbot.waitUntil(lambda: popup._thread is None)
        window = _popup(shell)
        window.setWidth(window.minimumWidth())
        popup.document.setPlainText("Частина")
        popup.changed.emit()
        QTest.qWait(50)
        for name in ("selection_ai", "selection_retry", "selection_copy", "selection_close"):
            part = _part(shell, name)
            assert part.isVisible(), name
            left = part.mapToScene(QPointF(0, 0)).x()
            assert left >= 0 and left + part.width() <= window.width(), name


def test_the_focus_goes_to_the_result_after_another_try(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    answers = Mock(side_effect=[ProviderUnavailableError("down"), "Привіт"])
    popup = show(_Scripted(answers))
    qtbot.waitUntil(lambda: popup._thread is None)
    qtbot.waitUntil(_popup(shell).isActive)
    _part(shell, "selection_retry").forceActiveFocus()
    QTest.keyClick(_popup(shell), Qt.Key.Key_Return)
    # A second press of the key must not reach another button.
    QTest.keyClick(_popup(shell), Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: popup.tone == "done")
    assert _part(shell, "selection_text").hasActiveFocus()


def test_a_text_for_ai_is_not_lost_while_the_window_is_busy(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    release = Event()

    def answer() -> str:
        release.wait(5)
        return "Late"

    popup = show(_Scripted(answer), can_open_in_ai=True)
    finished = Mock()
    popup.finished.connect(finished)
    popup.open_in_ai()
    # A question opens before the request has ended.
    shell._ask("Delete?", "Really?", "Delete", Mock())
    release.set()
    qtbot.waitUntil(lambda: popup._thread is None)
    assert popup.message.startswith("The main window is busy") and popup.text == "Hello"
    finished.assert_not_called()
    assert _popup(shell).isVisible() and not _part(shell, "selection_ai").isEnabled()
    shell.answer_question(False, False)
    popup.open_in_ai()
    finished.assert_called_once_with(True)


def test_the_open_list_of_what_stays_locks_the_way_to_ai(
    shell: Shell, show: Callable[..., SelectionController]
) -> None:
    show(None, can_open_in_ai=True)
    assert _part(shell, "selection_ai").isEnabled()
    shell.show_left(True)
    assert not _part(shell, "selection_ai").isEnabled()
    shell.show_left(False)


def test_a_capture_from_the_button_does_not_show_the_popup(
    shell: Shell,
    show: Callable[..., SelectionController],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show(_Scripted(lambda: "Done"))
    window = _popup(shell)
    seen: list[float] = []
    monkeypatch.setattr(shell.capture, "start", lambda: seen.append(window.opacity()))
    shell.capture_screen()
    assert window.opacity() == 0
    qtbot.waitUntil(lambda: bool(seen))
    assert seen == [0] and window.opacity() == 1
    shell.capture_screen()
    shell.cancel_capture()
    assert window.opacity() == 1


@pytest.fixture
def saved(shell: Shell, qtbot: QtBot, tmp_path: Path) -> SavedStore:
    """Let the stars work without the app. The history stays off."""
    path = tmp_path / "saved.sqlite3"
    shell.saved.set_path(path)
    qtbot.waitUntil(lambda: shell.saved._worker is None)
    return SavedStore(path)


def _finish(shell: Shell, popup: SelectionController, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: popup._thread is None and popup.tone == "done")
    qtbot.waitUntil(_popup(shell).isActive)


def _accessible_name(part: QQuickItem) -> str:
    interface = QAccessible.queryAccessibleInterface(part)
    assert interface is not None
    return interface.text(QAccessible.Text.Name)


def _wait_for_star(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: shell.saved.can_change)


def test_the_star_saves_and_removes_with_the_keyboard(
    shell: Shell, show: Callable[..., SelectionController], saved: SavedStore, qtbot: QtBot
) -> None:
    popup = show(_Scripted(lambda: "Привіт"))
    said: list[str] = []
    _finish(shell, popup, qtbot)
    popup.announced.connect(said.append)
    star = _part(shell, "selection_star")
    assert star.isEnabled() and not star.property("checked")
    assert _accessible_name(star) == "Keep this translation in Saved"
    star.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(_popup(shell), Qt.Key.Key_Return)
    _wait_for_star(shell, qtbot)
    (entry,) = saved.search("")
    assert (entry.source_lang, entry.target_lang) == (Language.AUTO, Language.UK)
    assert (entry.source_text, entry.target_text) == ("Hello", "Привіт")
    assert entry.provider == "dlx"
    assert star.property("checked") and star.hasActiveFocus()
    assert _accessible_name(star) == "Remove from saved translations"
    QTest.keyClick(_popup(shell), Qt.Key.Key_Space)
    _wait_for_star(shell, qtbot)
    assert not saved.search("") and not star.property("checked")
    assert said == ["Translation added to Saved.", "Removed from saved translations."]


def test_the_star_takes_the_second_language(
    shell: Shell, show: Callable[..., SelectionController], saved: SavedStore, qtbot: QtBot
) -> None:
    popup = show(_Languages(Language.UK), second=Language.DE)
    _finish(shell, popup, qtbot)
    assert popup.is_redirected
    _press(shell, "selection_star")
    _wait_for_star(shell, qtbot)
    assert [entry.target_lang for entry in saved.search("")] == [Language.DE]


def test_the_popup_and_the_text_page_share_one_entry(
    shell: Shell, show: Callable[..., SelectionController], saved: SavedStore, qtbot: QtBot
) -> None:
    # Windows ends its lines in another way than the Text page.
    text = "One\r\nTwo\u00a0words\r\n"
    translator = _Languages(Language.EN)
    popup = show(translator, text=text)
    _finish(shell, popup, qtbot)
    _press(shell, "selection_star")
    _wait_for_star(shell, qtbot)
    # The Text page translates the same text itself.
    page = shell.translation
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=translator, request_delay=0))
    page.replace_text(page.source_document, text)
    shell.translate()
    qtbot.waitUntil(lambda: page.savable is not None)
    assert shell.is_starred and popup.is_starred
    # A star taken away there goes out here too.
    shell.toggle_star()
    _wait_for_star(shell, qtbot)
    assert not saved.search("") and not popup.is_starred


def test_a_star_that_cannot_be_stored_says_so(
    shell: Shell,
    show: Callable[..., SelectionController],
    saved: SavedStore,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    popup = show(_Scripted(lambda: "Привіт"))
    _finish(shell, popup, qtbot)
    problems: list[str] = []
    popup.announced.connect(problems.append)
    with monkeypatch.context() as patch:
        patch.setattr(SavedStore, "add", Mock(side_effect=OSError("disk")))
        for _ in range(2):
            _press(shell, "selection_star")
            _wait_for_star(shell, qtbot)
    problem = "Could not change the saved translations."
    assert _part(shell, "selection_problem").property("text") == problem
    assert problems == [problem] * 2
    assert not popup.is_starred and popup.can_open_in_text
    _press(shell, "selection_star")
    _wait_for_star(shell, qtbot)
    assert popup.is_starred and popup.tone == "done" and len(saved.search("")) == 1
    # What a star of the main window says does not belong here.
    said = Mock()
    popup.announced.connect(said)
    shell.saved.message_changed.emit("Another star")
    said.assert_not_called()


def test_the_new_buttons_wait_and_go_after_an_error(
    shell: Shell, show: Callable[..., SelectionController], saved: SavedStore, qtbot: QtBot
) -> None:
    release = Event()

    def answer() -> str:
        assert release.wait(5)
        raise TranslationError("bad")

    popup = show(_Scripted(answer))
    parts = [_part(shell, name) for name in ("selection_star", "selection_open_text")]
    try:
        assert all(part.isVisible() and not part.isEnabled() for part in parts)
        popup.toggle_star()
        popup.open_in_text()
    finally:
        release.set()
    qtbot.waitUntil(lambda: popup.has_failed)
    assert not any(part.isVisible() for part in parts)
    assert not saved.search("") and popup.selection is None


def test_open_in_text_sends_nothing_and_undo_brings_the_draft_back(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    page = shell.translation
    translator = Mock(wraps=_Languages(Language.EN))
    translator.name = "dlx"
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=translator, request_delay=0))
    page.replace_text(page.source_document, "Draft")
    source = item(shell, "source_text")
    source.forceActiveFocus()
    for key in (Qt.Key.Key_A, Qt.Key.Key_B):
        QTest.keyClick(shell.window, key)
    draft = page.source_document.toPlainText()
    click(shell, "nav_settings")
    page.choose_source("DE")
    popup = show(translator, own=Language.PL)
    _finish(shell, popup, qtbot)
    sent = translator.translate.call_count
    shown = popup.document.toPlainText()
    button = _part(shell, "selection_open_text")
    assert _accessible_name(button) == "Open in Text"
    button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(_popup(shell), Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: shell.popup.view is None)
    assert source.isVisible() and source.property("text") == "Hello"
    assert item(shell, "result_text").property("text") == shown
    assert page.languages == (Language.AUTO, Language.PL)
    assert page.detected_source is Language.EN and page.is_current
    QTest.qWait(50)
    assert translator.translate.call_count == sent
    qtbot.waitUntil(shell.window.isActive)
    assert source.hasActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert source.property("text") == draft


def test_open_in_text_sends_nothing_while_typing_translates(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    request = Mock()
    request.fits.return_value = True
    shell.automatic.set_connection(request)
    shell.automatic.set_enabled(True)
    popup = show(_Languages(Language.EN))
    _finish(shell, popup, qtbot)
    _press(shell, "selection_open_text")
    qtbot.waitUntil(lambda: shell.popup.view is None)
    qtbot.waitUntil(lambda: not shell.automatic._typing.isActive())
    assert shell.automatic.state == "current"
    request.translate.assert_not_called()
    assert shell.automatic._request is None


def test_open_in_text_leaves_the_ai_mode(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot, tmp_path: Path
) -> None:
    client = gemini_client(tmp_path, free="invented")
    shell.set_ai_prices(client, GeminiLimits())
    shell.set_dlx_connection("Ready", TranslationJob(translator=client))
    shell.tools.set_ai_mode(True)
    assert shell.ai_mode
    page = shell.translation
    page.replace_text(page.source_document, "Draft for AI")
    popup = show(_Languages(Language.EN), can_open_in_ai=True)
    _finish(shell, popup, qtbot)
    _press(shell, "selection_open_text")
    qtbot.waitUntil(lambda: shell.popup.view is None)
    assert not shell.ai_mode
    assert item(shell, "source_text").property("text") == "Hello"
    assert page.savable is not None and page.savable.provider == "dlx"
    page.source_document.undo()
    assert page.source_document.toPlainText() == "Draft for AI"


def test_open_in_text_keeps_the_translation_while_the_settings_ask(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    popup = show(_Languages(Language.EN))
    _finish(shell, popup, qtbot)
    click(shell, "nav_settings")
    shell.settings.edit("retries", 1)
    popup.open_in_text()
    assert shell.question["title"] == "Discard changes?"
    assert not _part(shell, "selection_open_text").isEnabled()
    shell.answer_question(False, False)
    QTest.qWait(20)
    assert shell.settings.dirty and popup.can_open_in_text
    assert not item(shell, "source_text").property("text")
    popup.open_in_text()
    shell.answer_question(True, False)
    qtbot.waitUntil(lambda: shell.popup.view is None)
    assert item(shell, "source_text").property("text") == "Hello"


def test_open_in_text_waits_for_a_long_text_and_undo_brings_it_back(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> None:
    page = shell.translation
    long = "A line of a long text.\n" * 3_000
    popup = show(_Languages(Language.EN), text=long)
    _finish(shell, popup, qtbot)
    draft = "Draft of a long text.\n" * 60_000
    page.replace_text(page.source_document, draft)
    # A half of the draft could not come back.
    assert page.is_loading and not popup.can_open_in_text
    assert popup.selection is not None
    shell.open_selection_in_text(popup.selection)
    assert shell.popup.view is not None
    qtbot.waitUntil(lambda: popup.can_open_in_text, timeout=20_000)
    popup.open_in_text()
    qtbot.waitUntil(lambda: not page.is_loading, timeout=20_000)
    assert page.source_document.toPlainText() == long and page.is_current
    page.source_document.undo()
    assert page.source_document.toPlainText() == draft


@pytest.mark.parametrize("ai", [False, True])
@pytest.mark.parametrize("language", ["en", "uk"])
def test_every_button_fits_the_narrowest_popup(
    qapp: QApplication,
    shell: Shell,
    show: Callable[..., SelectionController],
    saved: SavedStore,
    qtbot: QtBot,
    language: UiLanguage,
    ai: bool,
) -> None:
    with interface_language(qapp, language):
        popup = show(_Languages(Language.EN), can_open_in_ai=ai)
        _finish(shell, popup, qtbot)
        window = _popup(shell)
        window.setWidth(window.minimumWidth())
        QTest.qWait(50)
        names = ["selection_star", "selection_close", "selection_open_text", "selection_copy"]
        parts = [_part(shell, name) for name in names + ["selection_ai"] * ai]
        places = [
            QRectF(part.mapToScene(QPointF(0, 0)), QSizeF(part.width(), part.height()))
            for part in parts
        ]
        whole = QRectF(0, 0, window.width(), window.height())
        assert window.width() == 420
        for index, place in enumerate(places):
            assert parts[index].isVisible() and whole.contains(place), names[index]
            assert not any(place.intersects(other) for other in places[index + 1 :])
        # The main button stands on the right, the ways out of the popup on the left.
        assert places[3].right() == window.width() - 12 and places[2].left() == 12
        # The keyboard alone reaches every one of them.
        reached = set()
        for _ in range(12):
            QTest.keyClick(window, Qt.Key.Key_Tab)
            reached.add(window.activeFocusItem())
        assert reached.issuperset(parts)


SOURCE = object()


@pytest.fixture
def insertable(
    shell: Shell, show: Callable[..., SelectionController], qtbot: QtBot
) -> tuple[SelectionController, list[tuple[str, object]]]:
    popup = show(_Scripted(lambda: "Гавань"))
    requests: list[tuple[str, object]] = []
    shell.popup.insert_requested.connect(lambda text, source: requests.append((text, source)))
    # Without the window of the text there is nowhere to insert it.
    _finish(shell, popup, qtbot)
    assert not popup.can_insert
    popup.translate("Harbour", None, None, SOURCE)  # type: ignore[arg-type]
    assert not popup.can_insert
    _finish(shell, popup, qtbot)
    assert popup.can_insert
    return popup, requests


def test_insert_closes_the_popup_only_when_the_text_was_taken(
    shell: Shell, insertable: tuple[SelectionController, list[tuple[str, object]]], qtbot: QtBot
) -> None:
    popup, requests = insertable
    announced: list[str] = []
    popup.announced.connect(announced.append)
    _press(shell, "selection_insert")
    assert requests == [(popup.document.toPlainText(), SOURCE)]
    assert not _part(shell, "selection_insert").isEnabled()
    shell.popup.insertion_ended(Insertion.CLOSED)
    problem = _part(shell, "selection_insert_problem")
    assert problem.isVisible() and problem.property("text") == announced[-1]
    assert "closed" in announced[-1] and "Ctrl+V" in announced[-1]
    # The user can try again, and the old reason goes away.
    _press(shell, "selection_insert")
    shell.popup.insertion_ended(Insertion.CANCELLED)
    assert popup.can_insert and not problem.isVisible()
    _press(shell, "selection_insert")
    assert len(requests) == 3 and not problem.isVisible()
    shell.popup.insertion_ended(Insertion.TAKEN)
    qtbot.waitUntil(lambda: shell.popup.view is None)
    # A late answer finds no popup.
    shell.popup.insertion_ended(Insertion.NOT_TAKEN)


def test_closing_the_popup_cancels_the_insertion(
    shell: Shell, insertable: tuple[SelectionController, list[tuple[str, object]]], qtbot: QtBot
) -> None:
    popup, _requests = insertable
    popup.insert()
    with qtbot.waitSignal(shell.popup.insert_cancelled, timeout=1000):
        popup.close()


def test_an_insertion_says_nothing_about_a_later_translation(
    shell: Shell, insertable: tuple[SelectionController, list[tuple[str, object]]], qtbot: QtBot
) -> None:
    popup, _requests = insertable
    for result in (Insertion.TAKEN, Insertion.NOT_TAKEN):
        popup.insert()
        popup.translate("Port", None, None, SOURCE)  # type: ignore[arg-type]
        shell.popup.insertion_ended(result)
        assert shell.popup.view is not None and not popup.insert_problem
        _finish(shell, popup, qtbot)
        assert popup.can_insert


@pytest.mark.parametrize(
    "result", [result for result in Insertion if result.name not in ("TAKEN", "CANCELLED")]
)
def test_every_obstacle_has_its_words(
    result: Insertion,
    insertable: tuple[SelectionController, list[tuple[str, object]]],
    shell: Shell,
) -> None:
    popup, _requests = insertable
    popup.insert()
    shell.popup.insertion_ended(result)
    copied = "cop" in popup.insert_problem and "Ctrl+V" in popup.insert_problem
    assert copied is (result is not Insertion.NOT_COPIED) and popup.insert_problem
