"""Exercise tray lifecycle, tooltip state, and profile activation."""

from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import click, item, write

from dlx_tray import app, config
from dlx_tray.config import Settings
from dlx_tray.ui import tray as tray_module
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
    assert shell.enable_tray(QIcon(icon), lambda: 110.0)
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


@pytest.mark.usefixtures("ai_available")
def test_tooltip_reuses_provider_state_until_cooldown_expires(
    tray_shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tray_shell
    click(shell, "nav_ai")
    shell.set_dlx_connection("Using Cloud AI")
    shell.set_selection_status("Using external DLX server")
    shell.translation._show_provider("deepl")
    shell.window.close()
    now = 100.0
    monkeypatch.setattr(tray_module, "monotonic", lambda: now)
    tray = shell.findChild(TrayIcon)
    assert tray is not None
    tray.update_tooltip()
    assert "Provider: DeepL API" in tray.toolTip()
    assert "Using Cloud AI" in tray.toolTip()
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
