"""Exercise tray lifecycle, tooltip state, and profile activation."""

from contextlib import ExitStack
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon
from pytestqt.qtbot import QtBot

from dlx_tray import app, config
from dlx_tray.config import Settings
from dlx_tray.ui import tray as tray_module
from dlx_tray.ui.main_window import MainWindow
from dlx_tray.ui.single_instance import single_instance
from dlx_tray.ui.tray import TrayIcon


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
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "get_deepl_api_key", lambda _override: None)
    settings = Settings(dlx_mode="official_only", selection_hotkey="")
    with single_instance(tmp_path) as primary, ExitStack() as stack:
        assert primary is not None

        def exit_window() -> None:
            try:
                window = next(
                    widget
                    for widget in qapp.topLevelWidgets()
                    if isinstance(widget, MainWindow) and widget.isVisible()
                )
                assert primary.isListening()
                window.exit_action.trigger()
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
                    window = next(
                        w
                        for w in qapp.topLevelWidgets()
                        if isinstance(w, MainWindow) and not w.is_closed
                    )
                    assert window.isVisible() is not tray_available
                    if tray_available:
                        tray = window.findChild(QSystemTrayIcon)
                        assert tray is not None and tray.isVisible()
                        with single_instance(tmp_path, activate=False) as duplicate:
                            assert duplicate is None
                        assert not window.isVisible()
                        with single_instance(tmp_path) as manual:
                            assert manual is None
                        qtbot.waitUntil(window.isVisible)
                    window.exit_action.trigger()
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
    monkeypatch.setattr(
        QMessageBox, "critical", lambda _parent, _title, text: messages.append(text)
    )
    icon = qapp.windowIcon()
    try:
        assert app.run([]) == 1
    finally:
        qapp.setWindowIcon(icon)
    assert messages == [
        "Не вдалося відкрити DLX Tray. Перевірте, чи програму вже запущено."  # noqa: RUF001
    ]


@pytest.fixture
def tray_window(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    window = MainWindow()
    qtbot.addWidget(window)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    window.enable_tray(QIcon(icon), lambda: 110.0)
    return window


def test_minimize_close_and_restore_keep_window_state(
    tray_window: MainWindow, qtbot: QtBot
) -> None:
    window = tray_window
    window.showMaximized()
    window.source_editor.setPlainText("Keep this text")
    window.showMinimized()
    qtbot.waitUntil(lambda: not window.isVisible())
    tray = window.findChild(QSystemTrayIcon)
    assert tray is not None and tray.isVisible()
    tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    assert window.isVisible() and window.isMaximized()
    assert not window.close()
    assert not window.isVisible()
    menu = tray.contextMenu()
    assert menu is not None
    menu.actions()[0].trigger()
    assert window.isVisible() and window.isMaximized()
    assert window.source_editor.toPlainText() == "Keep this text"


@pytest.mark.usefixtures("ai_available")
def test_tooltip_reuses_provider_state_until_cooldown_expires(
    tray_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = tray_window
    window.show()
    window.ai_button.click()
    window.set_dlx_connection("Using Cloud AI")
    window.set_selection_status("Using external DLX server")
    window.translation._show_provider("deepl")
    window.close()
    now = 100.0
    monkeypatch.setattr(tray_module, "monotonic", lambda: now)
    tray = window.findChild(TrayIcon)
    assert tray is not None
    tray.update_tooltip()
    assert "Provider: DeepL API" in tray.toolTip()
    assert "Using Cloud AI" in tray.toolTip()
    assert "Selection hotkey: Using external DLX server" in tray.toolTip()
    assert "DLX cooldown: 10 s" in tray.toolTip()
    now = 111.0
    tray.update_tooltip()
    assert "DLX cooldown" not in tray.toolTip()


def test_exit_from_hidden_tray_exits_event_loop(
    qapp: QApplication, tray_window: MainWindow
) -> None:
    window = tray_window
    window.show()
    window.close()
    tray = window.findChild(QSystemTrayIcon)
    assert tray is not None
    # Fail promptly if the hidden window closes without exiting QApplication.
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: qapp.exit(2))
    timeout.start(1000)
    QTimer.singleShot(0, window.exit_action.trigger)
    try:
        assert qapp.exec() == 0
        assert not tray.isVisible()
    finally:
        timeout.stop()


def test_declining_exit_keeps_unsaved_file(
    tray_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = tray_window
    window.show()
    window.files.unsaved = True
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No)
    window.close()
    assert not window.isVisible()
    window.exit_action.trigger()
    assert window.isVisible()
    assert window.files.unsaved
    assert not window.close()
    assert not window.isVisible()
