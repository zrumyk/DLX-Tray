"""Start the QML shell offscreen and use it through its objects."""

import os
import subprocess
import sysconfig
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray, QObject, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPixmap
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QSystemTrayIcon, QWidget
from pytestqt.qtbot import QtBot

from dlx_tray import __version__, app, config
from dlx_tray.config import Settings
from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import JobResult
from dlx_tray.ui import shell as shell_module
from dlx_tray.ui.selection_popup import SelectionPopup
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.window_placement import Placement, fit_to_screen, read_placement, write_placement

QML = Path(shell_module.__file__).with_name("qml")


@pytest.fixture
def shell(qtbot: QtBot, qtlog: pytest.LogCaptureFixture) -> Iterator[Shell]:
    shell = Shell(source=Language.AUTO, target=Language.UK)
    shell.show()
    qtbot.waitUntil(shell.window.isExposed)
    yield shell
    shell.hide_tray()
    shell.stop_translation()
    shell.release()
    # A binding error or an unknown name only prints a warning.
    assert not [record.message for record in qtlog.records if ".qml" in record.message]


def _item(shell: Shell, name: str) -> QQuickItem:
    item = shell.window.findChild(QQuickItem, name)
    assert item is not None, name
    return item


def _click(shell: Shell, name: str) -> None:
    item = _item(shell, name)
    center = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    QTest.mouseClick(
        shell.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center
    )


def test_qml_files_pass_qmllint() -> None:
    linter = "pyside6-qmllint.exe" if os.name == "nt" else "pyside6-qmllint"
    # With relative paths qmllint does not recognise the singleton in qmldir.
    result = subprocess.run(
        [Path(sysconfig.get_path("scripts")) / linter, "--max-warnings", "0", *QML.glob("*.qml")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_theme_colours_have_enough_contrast(shell: Shell) -> None:
    def luminance(color: QColor) -> float:
        parts = [
            value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
            for value in (color.redF(), color.greenF(), color.blueF())
        ]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    def contrast(front: str, back: str) -> float:
        light, dark = sorted(
            (luminance(theme.property(front)), luminance(theme.property(back))), reverse=True
        )
        return (light + 0.05) / (dark + 0.05)

    text = [
        (ink, back)
        for ink in ("ink", "muted")
        for back in ("canvas", "surface", "sunken", "accentSoft", "hover")
    ]
    text += [("accentInk", "accent"), ("danger", "surface"), ("warn", "surface")]
    text += [("ink", "warnSoft")]
    shapes = [("accent", "surface"), ("accent", "accentSoft"), ("control", "surface")]
    shapes += [("control", "canvas"), ("warn", "warnSoft")]
    theme = shell.window.property("theme")
    # The offscreen platform has no colour scheme to follow.
    for dark in (False, True):
        theme.setProperty("dark", dark)
        for limit, pairs in ((4.5, text), (3.0, shapes)):
            for front, back in pairs:
                assert contrast(front, back) >= limit, (dark, front, back)


def test_rail_opens_pages_with_mouse_and_keyboard(shell: Shell, qtbot: QtBot) -> None:
    window = shell.window
    assert not _item(shell, "nav_ai").isEnabled()
    assert _item(shell, "source_languages").isVisible()
    _click(shell, "nav_about")
    assert _item(shell, "nav_about").property("checked")
    assert __version__ in _item(shell, "version").property("text")
    assert not _item(shell, "source_languages").isVisible()
    _item(shell, "nav_text").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert _item(shell, "nav_files").hasActiveFocus()
    QTest.keyClick(window, Qt.Key.Key_Return)
    assert _item(shell, "nav_files").property("checked")
    # The disabled AI entry is skipped.
    for _ in range(3):
        QTest.keyClick(window, Qt.Key.Key_Tab)
    assert _item(shell, "nav_settings").hasActiveFocus()
    wide = _item(shell, "nav_text").width()
    window.setWidth(700)
    qtbot.waitUntil(lambda: _item(shell, "nav_text").width() < wide / 2)


def test_language_bar_follows_the_controller(shell: Shell) -> None:
    source, target = _item(shell, "source_languages"), _item(shell, "target_languages")
    swap, detected = _item(shell, "swap"), _item(shell, "detected_language")
    assert source.property("displayText") == "Auto-detect"
    assert target.property("displayText") == "Ukrainian"
    assert not swap.isEnabled()
    shell.translation._show_finished(JobResult("Text", Language.EN))
    assert detected.property("sentence") == "Detected: English" and swap.isEnabled()
    _click(shell, "swap")
    assert source.property("displayText") == "Ukrainian"
    assert target.property("displayText") == "English"
    assert not detected.property("sentence")
    source.forceActiveFocus()
    before = shell.selected_languages
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    assert shell.selected_languages[0] != before[0]
    # A later change from the controller still reaches the picker.
    shell.translation.choose_source("DE")
    assert source.property("displayText") == "German"


def test_status_line_shows_outcomes_and_connection(shell: Shell, qtbot: QtBot) -> None:
    text, details = _item(shell, "status_text"), _item(shell, "status_details")
    shell.set_dlx_connection("Starting DLX…")
    assert text.property("text") == "Starting DLX…" and not details.property("text")
    assert shell.status.tone == "wait"
    shell.translation.unavailable_reason = None
    shell.translation.connection_status = "DLX ready"
    shell.translation._show_provider("dlx")
    assert shell.status.tone == "ready"
    assert details.property("text") == "Provider: DLX"
    shell.show_message("Translation complete.")
    assert text.property("text") == "Translation complete."
    assert details.property("text") == "DLX ready · Provider: DLX"
    assert not _item(shell, "add_api_key").isVisible()
    shell.translation.key_offered = True
    shell.translation.status_changed.emit()
    with qtbot.waitSignal(shell.settings_requested):
        _click(shell, "add_api_key")
    assert not _item(shell, "add_api_key").isVisible()


def test_about_page_copies_diagnostics_and_exits(shell: Shell, qtbot: QtBot) -> None:
    _click(shell, "nav_about")
    with qtbot.waitSignal(shell.diagnostics_requested):
        _click(shell, "copy_diagnostics")
    shell.diagnostics_finished.emit("Diagnostics copied.")
    message = _item(shell, "diagnostics_message")
    assert message.isVisible() and message.property("text") == "Diagnostics copied."
    with qtbot.waitSignal(shell.closed):
        _click(shell, "exit")
    assert shell.is_closed and not shell.window.isVisible()


def test_tray_hides_restores_and_exits(
    shell: Shell, qapp: QApplication, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    assert shell.enable_tray(QIcon(icon), lambda: 0.0)
    window = shell.window
    # Windows reports both states for a minimized window that was maximized.
    window.showMaximized()
    window.setWindowStates(window.windowStates() | Qt.WindowState.WindowMinimized)
    qtbot.waitUntil(lambda: not window.isVisible())
    shell.restore_from_tray()
    assert window.isVisible() and shell.isMaximized()
    assert not window.close()
    assert not window.isVisible() and not shell.is_closed
    tray = shell.findChild(QSystemTrayIcon)
    assert tray is not None and tray.isVisible()
    # Fail promptly if the hidden window closes without exiting QApplication.
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: qapp.exit(2))
    timeout.start(2000)
    QTimer.singleShot(0, shell.exit_action.trigger)
    try:
        assert qapp.exec() == 0
    finally:
        timeout.stop()
    assert shell.is_closed and not tray.isVisible()


def test_exit_closes_the_popup_and_shows_other_dialogs(
    shell: Shell, qapp: QApplication, qtbot: QtBot
) -> None:
    dialog = QDialog()
    qtbot.addWidget(dialog)
    dialog.setModal(True)
    dialog.show()
    shell.window.hide()
    shell.exit_application()
    assert shell.window.isVisible() and not shell.is_closed
    assert QApplication.activeModalWidget() is dialog
    dialog.close()

    popup = SelectionPopup(
        None, "No text", None, cooldown_deadline=lambda: 0.0, can_open_in_ai=False
    )
    popup.show()
    assert qapp.activeModalWidget() is popup
    with qtbot.waitSignal(shell.closed):
        shell.exit_application()


def test_maximized_state_survives_the_first_show(qtbot: QtBot) -> None:
    shell = Shell()
    placement = Placement(QRect(40, 50, 700, 500), maximized=True)
    window = shell.window
    saved = write_placement(placement, window.frameGeometry(), window.geometry(), window.screen())
    assert shell.restoreGeometry(QByteArray(saved))
    shell.show()
    assert shell.isMaximized()
    assert shell.normalGeometry() == placement.normal
    shell.release()


def test_status_and_detected_language_fit_a_narrow_window(shell: Shell, qtbot: QtBot) -> None:
    shell.window.setWidth(640)
    shell.set_dlx_connection("Using an external DLX server at 127.0.0.1")
    shell.translation._show_provider("dlx")
    shell.translation.key_offered = True
    shell.show_message("Translation complete. Could not save to history.")
    shell.translation.detected_source = Language.PT
    shell.translation.state_changed.emit()
    text, details = _item(shell, "status_text"), _item(shell, "status_details")
    detected = _item(shell, "detected_language")
    qtbot.waitUntil(lambda: detected.property("text") == "Portuguese")
    assert detected.property("hint") == "Detected: Portuguese"
    # The offscreen platform has only wide placeholder glyphs, so check the shares.
    qtbot.waitUntil(lambda: 0 < details.width() <= 0.35 * 640)
    assert text.width() >= 150
    shell.window.setWidth(1800)
    qtbot.waitUntil(lambda: detected.property("text") == "Detected: Portuguese")


def test_placement_is_compatible_with_widgets(qtbot: QtBot, shell: Shell) -> None:
    widget = QWidget()
    qtbot.addWidget(widget)
    widget.setGeometry(40, 50, 700, 500)
    widget.show()
    saved = widget.saveGeometry()
    assert read_placement(bytes(saved.data())) == Placement(QRect(40, 50, 700, 500))
    assert shell.restoreGeometry(saved)
    assert shell.normalGeometry() == QRect(40, 50, 700, 500)
    shell.window.setGeometry(30, 60, 720, 510)
    restored = QWidget()
    qtbot.addWidget(restored)
    assert restored.restoreGeometry(shell.saveGeometry())
    assert restored.geometry() == QRect(30, 60, 720, 510)
    assert shell.normalGeometry() == QRect(30, 60, 720, 510)
    shell.window.showMaximized()
    placement = read_placement(bytes(shell.saveGeometry().data()))
    assert placement == Placement(QRect(30, 60, 720, 510), maximized=True)

    assert read_placement(b"\0" * 66) is None
    assert read_placement(bytes(saved.data())[:30]) is None
    screen = QGuiApplication.primaryScreen()
    area = screen.availableGeometry()
    distant = QRect(QPoint(90_000, 90_000), area.size() * 2)
    assert area.contains(fit_to_screen(distant, title_height=32))
    data = write_placement(Placement(distant), distant, distant, screen)
    assert len(data) == len(saved.data())


def test_app_runs_with_the_shell(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "get_deepl_api_key", lambda _override: None)
    shells: list[Shell] = []

    class RecordedShell(Shell):
        def show(self) -> None:
            super().show()
            shells.append(self)
            QTimer.singleShot(0, self.close_with_new_language)

        def close_with_new_language(self) -> None:
            self.translation.choose_target("DE")
            self.window.setGeometry(20, 40, 800, 600)
            self.exit_application()

    monkeypatch.setattr(shell_module, "Shell", RecordedShell)
    settings = Settings(dlx_mode="official_only", selection_hotkey="")
    with ExitStack() as stack:
        assert app._run_window(qapp, settings, stack, qml=True) == 0
    saved = Settings.load(tmp_path / "settings.json", env_file=None)
    assert saved.target_lang == Language.DE and saved.window_geometry
    placement = read_placement(bytes.fromhex(saved.window_geometry))
    assert placement is not None and placement.normal == QRect(20, 40, 800, 600)
    assert shells[0].status.text == "Add a DeepL API key in Settings"
    assert isinstance(shells[0], QObject)
