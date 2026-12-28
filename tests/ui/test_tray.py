"""Exercise tray lifecycle, tooltip state, and profile activation."""

import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.ui.conftest import RunShell
from tests.ui.qml_view import item, use_ai, write

from dlx_tray import app, config
from dlx_tray.config import Settings
from dlx_tray.ui import shortcuts
from dlx_tray.ui import tray as tray_module
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.single_instance import single_instance
from dlx_tray.ui.tray import TrayIcon


@pytest.fixture
def shells(monkeypatch: pytest.MonkeyPatch) -> list[Shell]:
    """The windows that the app creates."""
    shells: list[Shell] = []

    class RecordedShell(Shell):
        def __init__(self, **options: Any) -> None:
            super().__init__(**options)
            shells.append(self)

    monkeypatch.setattr(app, "Shell", RecordedShell)
    return shells


def test_launch_with_same_profile_contacts_primary(qtbot: QtBot, tmp_path: Path) -> None:
    with single_instance(tmp_path) as primary:
        assert primary is not None
        with single_instance(tmp_path, activate=False) as duplicate:
            assert duplicate is None
        assert not primary.hasPendingConnections()
        with qtbot.waitSignal(primary.newConnection), single_instance(tmp_path) as duplicate:
            assert duplicate is None
        assert primary.hasPendingConnections()
        with single_instance(tmp_path / "other") as other:
            assert other is not None
    with single_instance(tmp_path) as restarted:
        assert restarted is not None


def test_accepted_exit_stops_activation_before_profile_cleanup(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shells: list[Shell]
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "get_deepl_api_key", lambda _override: None)
    settings = Settings(dlx_mode="official_only", selection_hotkey="")
    with single_instance(tmp_path) as primary, ExitStack() as stack:
        assert primary is not None

        def exit_window() -> None:
            try:
                (shell,) = shells
                assert shell.window.isVisible()
                assert primary.isListening()
                shell.exit_action.trigger()
                assert not primary.isListening()
                assert (tmp_path / "instance.lock").is_file()
            except Exception:
                qapp.exit(2)
                raise

        QTimer.singleShot(0, exit_window)
        assert app._run_window(qapp, settings, stack, primary) == 0
    assert not (tmp_path / "instance.lock").exists()


@pytest.mark.parametrize("tray_available", [True, False])
def test_autostart_uses_tray_when_available(
    qapp: QApplication,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tray_available: bool,
    shells: list[Shell],
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "get_deepl_api_key", lambda _override: None)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: tray_available)
    icon = qapp.windowIcon()
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.blue)
    qapp.setWindowIcon(QIcon(pixmap))
    try:
        with single_instance(tmp_path) as primary, ExitStack() as stack:
            assert primary is not None

            def check_window() -> None:
                try:
                    (shell,) = shells
                    window = shell.window
                    assert window.isVisible() is not tray_available
                    if tray_available:
                        tray = shell.findChild(QSystemTrayIcon)
                        assert tray is not None and tray.isVisible()
                        with single_instance(tmp_path, activate=False) as duplicate:
                            assert duplicate is None
                        assert not window.isVisible()
                        with single_instance(tmp_path) as manual:
                            assert manual is None
                        qtbot.waitUntil(window.isVisible)
                    shell.exit_action.trigger()
                except Exception:
                    qapp.exit(2)
                    raise

            QTimer.singleShot(0, check_window)
            settings = Settings(dlx_mode="official_only", selection_hotkey="")
            assert app._run_window(qapp, settings, stack, primary, start_in_tray=True) == 0
    finally:
        qapp.setWindowIcon(icon)


def test_activation_error_uses_the_configured_language(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_to_activate(_profile: Path, *, activate: bool) -> None:
        assert activate
        raise OSError("Activation failed")

    monkeypatch.setattr(app, "QApplication", lambda _argv: qapp)
    monkeypatch.setattr(app, "single_instance", fail_to_activate)
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DLX_UI_LANGUAGE", "uk")
    messages: list[str] = []
    monkeypatch.setattr(app, "show_error", messages.append)
    icon = qapp.windowIcon()
    try:
        assert app.run([]) == 1
    finally:
        qapp.setWindowIcon(icon)
    assert messages == [
        "Не вдалося відкрити DLX Tray. Перевірте, чи програму вже запущено."  # noqa: RUF001
    ]


@pytest.fixture
def tray_shell(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> Shell:
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    assert shell.tray.enable(QIcon(icon), lambda: 110.0)
    return shell


def test_tray_icon_and_menu_restore_the_window(tray_shell: Shell) -> None:
    window = tray_shell.window
    write(tray_shell, "Keep this text")
    window.showMaximized()
    tray = tray_shell.findChild(QSystemTrayIcon)
    assert tray is not None and tray.isVisible()
    menu = tray.contextMenu()
    assert menu is not None
    for restore in (
        lambda: tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger),
        menu.actions()[0].trigger,
    ):
        assert not window.close()
        assert not window.isVisible()
        restore()
        assert window.isVisible() and tray_shell.isMaximized()
    assert item(tray_shell, "source_text").property("text") == "Keep this text"


def test_tooltip_reuses_provider_state_until_cooldown_expires(
    tray_shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tray_shell
    use_ai(shell)
    shell.set_dlx_connection("AI is ready")
    shell.tray.selection_status = "Using external DLX server"
    shell.translation._show_provider("deepl")
    shell.window.close()
    now = 100.0
    monkeypatch.setattr(tray_module, "monotonic", lambda: now)
    tray = shell.findChild(TrayIcon)
    assert tray is not None
    tray.update_tooltip()
    assert "Provider: DeepL API" in tray.toolTip()
    assert "AI is ready" in tray.toolTip()
    assert "Selection hotkey: Using external DLX server" in tray.toolTip()
    assert "DLX cooldown: 10 s" in tray.toolTip()
    now = 111.0
    tray.update_tooltip()
    assert "DLX cooldown" not in tray.toolTip()


def test_declining_exit_keeps_unsaved_file(tray_shell: Shell) -> None:
    window = tray_shell.window
    tray_shell.files.unsaved = True
    window.close()
    assert not window.isVisible()
    tray_shell.exit_action.trigger()
    assert window.isVisible() and tray_shell.question
    tray_shell.answer_question(False, False)
    assert tray_shell.files.unsaved and not tray_shell.is_closed
    # The next close is an ordinary one again.
    assert not window.close()
    assert not window.isVisible()
    tray_shell.files.unsaved = False


def test_the_list_of_what_stays_closes_with_the_window(tray_shell: Shell) -> None:
    tray_shell.show_left(True)
    assert tray_shell.dialog_open
    tray_shell.window.close()
    # The shortcuts work again.
    assert not tray_shell.window.isVisible() and not tray_shell.dialog_open


def _action(tray: QSystemTrayIcon, text: str) -> QAction:
    menu = tray.contextMenu()
    assert menu is not None
    return next(action for action in menu.actions() if action.text().startswith(text))


def test_a_pause_leaves_the_shortcuts_to_other_apps(tray_shell: Shell) -> None:
    tray = tray_shell.findChild(TrayIcon)
    assert tray is not None
    normal = tray.icon().pixmap(32).toImage()
    pause = _action(tray, "Pause shortcuts")
    assert not tray_shell.shortcuts_blocked
    pause.trigger()
    assert pause.isChecked() and tray_shell.shortcuts_blocked
    assert not tray_shell.dialog_open
    assert "Shortcuts are paused" in tray.toolTip()
    assert tray.icon().pixmap(32).toImage() != normal
    # A question comes and goes without ending the pause.
    tray_shell._ask("Delete?", "Really?", "Delete", Mock())
    tray_shell.answer_question(False, False)
    assert tray_shell.shortcuts_blocked
    pause.trigger()
    assert not tray_shell.shortcuts_blocked and "paused" not in tray.toolTip()
    assert tray.icon().pixmap(32).toImage() == normal


def test_the_menu_starts_a_capture_also_during_a_pause(
    tray_shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Mock()
    monkeypatch.setattr(tray_shell.capture, "start", start)
    tray = tray_shell.findChild(TrayIcon)
    assert tray is not None
    capture = _action(tray, "Translate a part of the screen")
    tray_shell.tray.set_capture_shortcut("Ctrl+Shift+Y")
    assert capture.text().endswith("\tCtrl+Shift+Y")
    tray_shell.tray.set_capture_shortcut("")
    assert "\t" not in capture.text()
    tray_shell.window.close()
    _action(tray, "Pause shortcuts").trigger()
    capture.trigger()
    # A second time changes nothing.
    capture.trigger()
    assert not tray_shell.window.isVisible()
    # The menu must not be in the picture.
    start.assert_not_called()
    qtbot.waitUntil(lambda: start.called)
    assert not tray_shell.window.isVisible() and not tray_shell.capture_waits
    # With a question open, the window shows it instead.
    tray_shell._ask("Delete?", "Really?", "Delete", Mock())
    capture.trigger()
    assert tray_shell.window.isVisible() and not tray_shell.capture_waits
    tray_shell.answer_question(False, False)
    start.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook")
def test_the_app_pauses_both_hooks_and_names_the_ignored_programs(
    run_shell: RunShell, hotkey: SelectionHotkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dlx_tray.ui import _win32_hotkey as native
    from dlx_tray.ui.capture_hotkey import CaptureHotkey

    captures: list[CaptureHotkey] = []

    class Recorded(CaptureHotkey):
        def __init__(self, parent: QObject) -> None:
            super().__init__(parent)
            captures.append(self)

    monkeypatch.setattr(shortcuts, "CaptureHotkey", Recorded)

    def check(shell: Shell) -> None:
        (capture,) = captures
        assert hotkey._ignored == capture._ignored == {"game.exe"}
        selection_hook = native.KeyboardHook("Ctrl+Shift+Y", Mock(), lambda: 0)
        capture_hook = native.CaptureHook("Ctrl+Shift+X", Mock())
        hotkey._hook, capture._hook = selection_hook, capture_hook
        shell.tray.pause(True)
        assert selection_hook._paused and capture_hook.paused
        shell.tray.pause(False)
        assert not selection_hook._paused and not capture_hook.paused
        # A change in Settings counts at once.
        shell.settings.add_app("Other.EXE")
        shell.settings.save()
        assert selection_hook.ignored == capture_hook.ignored == {"game.exe", "other.exe"}
        hotkey._hook = capture._hook = None

    run_shell(
        Settings(dlx_mode="official_only", selection_hotkey="", ignored_apps=("game.exe",)), check
    )


def test_without_a_place_for_the_icon_the_window_cannot_hide(
    shell: Shell, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = Mock(return_value=False)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", place)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    tray = shell.tray
    assert not tray.enable(QIcon(icon), lambda: 0.0) and not tray.is_available
    tray.set_capture_shortcut("Ctrl+Shift+Y")
    tray.stop()
    place.return_value = True
    assert not tray.enable(QIcon(), lambda: 0.0) and not tray.is_available
    assert tray.enable(QIcon(icon), lambda: 0.0) and tray.is_available
    # Explorer has ended and took the tray with it.
    place.return_value = False
    assert not tray.is_available
