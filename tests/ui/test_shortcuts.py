"""Follow the global shortcuts from their hooks to the window, the popup and Settings."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QGuiApplication, QWindow
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.ui.conftest import RunShell

from dlx_tray.config import Settings
from dlx_tray.core.models import Language
from dlx_tray.ui import shortcuts
from dlx_tray.ui.capture_hotkey import CaptureHotkey
from dlx_tray.ui.screen_capture import ScreenCapture
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.text_insertion import TextInsertion

# A selection needs DLX in every mode.
pytestmark = pytest.mark.usefixtures("dlx_process")


class Hooks:
    """Both shortcuts of the app without the keyboard hooks of Windows."""

    def __init__(self) -> None:
        self.selection: SelectionHotkey
        self.capture: CaptureHotkey
        self.configured: list[tuple[str, str]] = []
        # What Windows refuses.
        self.refused: set[str] = set()
        self.stopped: list[str] = []


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch, qapp: QApplication) -> Hooks:
    hooks = Hooks()

    class Selection(SelectionHotkey):
        def __init__(self, parent: QObject) -> None:
            super().__init__(parent)
            hooks.selection = self

        def configure(self, shortcut: str) -> bool:
            hooks.configured.append(("selection", shortcut))
            return "selection" not in hooks.refused

        def stop(self) -> None:
            hooks.stopped.append("selection")
            super().stop()

    class Capture(CaptureHotkey):
        def __init__(self, parent: QObject) -> None:
            super().__init__(parent)
            hooks.capture = self
            self._hook: Any = SimpleNamespace(
                paused=False, capturing=False, showing=False, ignored=frozenset(), stop=Mock()
            )

        def configure(self, shortcut: str) -> bool:
            hooks.configured.append(("capture", shortcut))
            return "capture" not in hooks.refused

        def stop(self) -> None:
            hooks.stopped.append("capture")
            super().stop()

    monkeypatch.setattr(shortcuts, "SelectionHotkey", Selection)
    monkeypatch.setattr(shortcuts, "CaptureHotkey", Capture)
    monkeypatch.setattr(qapp, "platformName", lambda: "windows", raising=False)
    return hooks


def _settings(**values: object) -> Settings:
    return Settings.model_validate(
        {
            "dlx_mode": "official_only",
            "selection_hotkey": "Ctrl+Shift+K",
            "capture_hotkey": "Ctrl+Shift+Y",
            **values,
        }
    )


def test_both_shortcuts_start_with_the_app_and_stop_with_it(
    run_shell: RunShell, hooks: Hooks
) -> None:
    def check(shell: Shell) -> None:
        assert hooks.configured == [("selection", "Ctrl+Shift+K"), ("capture", "Ctrl+Shift+Y")]
        assert shell.images.shortcut == "Ctrl+Shift+Y"
        assert not shell.status.message and not hooks.stopped

    run_shell(_settings(), check)
    assert set(hooks.stopped) == {"selection", "capture"}


@pytest.mark.parametrize(
    ("refused", "message", "shown"),
    [
        ("selection", "Could not enable the selection hotkey.", "Ctrl+Shift+Y"),
        ("capture", "Could not enable the screen capture hotkey.", ""),
    ],
)
def test_a_refused_shortcut_is_named(
    run_shell: RunShell, hooks: Hooks, refused: str, message: str, shown: str
) -> None:
    hooks.refused.add(refused)

    def check(shell: Shell) -> None:
        assert shell.status.message == message
        # The interface names no shortcut that does nothing.
        assert shell.images.shortcut == shown

    run_shell(_settings(), check)


def test_settings_change_only_the_edited_shortcut(run_shell: RunShell, hooks: Hooks) -> None:
    def save(shell: Shell, name: str, value: str) -> None:
        hooks.configured.clear()
        shell.settings.edit(name, value)
        shell.settings.save()

    def check(shell: Shell) -> None:
        save(shell, "history_limit", "70")
        assert hooks.configured == []
        save(shell, "selection_hotkey", "Ctrl+Shift+M")
        assert hooks.configured == [("selection", "Ctrl+Shift+M")]
        save(shell, "capture_hotkey", "")
        assert hooks.configured == [("capture", "")]
        assert shell.images.shortcut == ""

    run_shell(_settings(), check)


def test_a_refused_shortcut_is_not_tried_with_every_save(run_shell: RunShell, hooks: Hooks) -> None:
    hooks.refused.update({"selection", "capture"})

    def check(shell: Shell) -> None:
        hooks.configured.clear()
        shell.status.show_message("")
        shell.settings.edit("history_limit", "70")
        shell.settings.save()
        assert hooks.configured == [] and "Could not enable" not in shell.status.message

    run_shell(_settings(), check)


def test_a_new_selection_shortcut_frees_the_same_one_for_the_capture(
    run_shell: RunShell, hooks: Hooks
) -> None:
    def check(shell: Shell) -> None:
        # Both have the same keys, so only the selection has them.
        assert hooks.configured == [("selection", "Ctrl+Shift+K"), ("capture", "")]
        hooks.configured.clear()
        shell.settings.edit("selection_hotkey", "Ctrl+Shift+M")
        shell.settings.save()
        assert hooks.configured == [("selection", "Ctrl+Shift+M"), ("capture", "Ctrl+Shift+K")]
        assert shell.images.shortcut == "Ctrl+Shift+K"

    run_shell(_settings(capture_hotkey="Ctrl+Shift+K"), check)


def test_the_keys_of_a_capture_reach_the_window(
    run_shell: RunShell, hooks: Hooks, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []
    for name in ("start", "cancel", "select_last", "select_monitor"):
        monkeypatch.setattr(ScreenCapture, name, lambda _self, name=name: called.append(name))

    def check(shell: Shell) -> None:
        called.clear()
        for signal, expected in (
            (hooks.capture.requested, "start"),
            (hooks.capture.cancelled, "cancel"),
            (hooks.capture.repeated, "select_last"),
            (hooks.capture.accepted, "select_monitor"),
        ):
            signal.emit()
            assert called == [expected]
            called.clear()

    run_shell(_settings(), check)


def test_the_hook_knows_when_a_capture_needs_its_keys(
    run_shell: RunShell, hooks: Hooks, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ScreenCapture, "start", Mock())

    def check(shell: Shell) -> None:
        hook: Any = hooks.capture._hook
        assert not hook.capturing and not hook.paused
        shell.capture_screen()
        # The shortcut is off during the capture, and its keys are on.
        assert hook.capturing and hook.paused
        shell.cancel_capture()
        assert not hook.capturing and not hook.paused
        monkeypatch.setattr(type(shell.screen_translation), "is_active", True)
        shell.screen_translation.active_changed.emit()
        assert hook.showing
        monkeypatch.setattr(type(shell.screen_translation), "is_active", False)
        shell.screen_translation.active_changed.emit()
        assert not hook.showing

    run_shell(_settings(), check)


def test_a_selected_text_goes_into_the_open_popup(
    run_shell: RunShell, hooks: Hooks, qtbot: QtBot
) -> None:
    def check(shell: Shell) -> None:
        shell.translation.set_target_language(Language.PL)

        def select(text: str) -> None:
            hooks.selection.selection_ready.emit(text, None)

        select("First")
        assert shell.popup.view is not None
        view = shell.popup.view
        assert view.controller.text == "First" and view.controller.target_code == "PL"
        qtbot.waitUntil(view.window.isActive)
        # The user works in the popup, so Ctrl+C twice there only copies.
        select("Copied in the popup")
        assert view.controller.text == "First"
        shell.window.requestActivate()
        qtbot.waitUntil(shell.window.isActive)
        select("Second")
        assert shell.popup.view is view and view.controller.text == "Second"
        qtbot.waitUntil(view.window.isActive)

    run_shell(_settings(), check)


def test_a_system_dialog_keeps_the_popup_away(
    run_shell: RunShell, hooks: Hooks, qtbot: QtBot
) -> None:
    def check(shell: Shell) -> None:
        dialog = QWindow()
        dialog.setModality(Qt.WindowModality.ApplicationModal)
        dialog.show()
        qtbot.waitUntil(lambda: QGuiApplication.modalWindow() is not None)
        hooks.selection.selection_ready.emit("Selected", None)
        assert shell.popup.view is None
        dialog.close()
        dialog.deleteLater()

    run_shell(_settings(), check)


def test_an_insertion_ends_the_keeper_first_and_pauses_the_shortcut(
    run_shell: RunShell, hooks: Hooks, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    monkeypatch.setattr(
        SelectionHotkey, "finish_clipboard", lambda _self: order.append("clipboard given back")
    )

    def start(insertion: TextInsertion, text: str, _source: object) -> None:
        order.append(text)
        insertion._thread = Mock()

    monkeypatch.setattr(TextInsertion, "start", start)

    def check(shell: Shell) -> None:
        pauses: list[bool] = []
        monkeypatch.setattr(hooks.selection, "set_paused", pauses.append)
        shell.popup.insert_requested.emit("Translation", object())
        assert order == ["clipboard given back", "Translation"]
        assert pauses == [True]
        insertion = shell.findChild(TextInsertion)
        assert isinstance(insertion, TextInsertion)
        insertion._thread = None
        insertion.finished.emit()
        assert pauses == [True, False]

    run_shell(_settings(), check)
