"""Start the QML shell offscreen and use it through its objects."""

import os
import re
import subprocess
import sysconfig
from contextlib import ExitStack
from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray, QObject, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QAccessible, QColor, QGuiApplication, QIcon, QPixmap
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import click, item, open_page

from dlx_tray import __version__, app, config
from dlx_tray.config import Settings, UiLanguage
from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import JobResult
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.window_placement import Placement, fit_to_screen, read_placement, write_placement

QML = Path(app.__file__).with_name("ui") / "qml"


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


def test_qml_uses_only_characters_of_its_fonts() -> None:
    """Windows looks for another font once for each run, which held the interface up for 0.4 s."""
    for file in sorted(QML.glob("*.qml")):
        text = file.read_text("utf-8")
        escaped = {int(code, 16) for code in re.findall(r"\\u([0-9A-Fa-f]{4})", text)}
        assert all(0xE000 <= code <= 0xF8FF for code in escaped), file.name
        others = {character for character in text if ord(character) > 0x7F}
        assert others <= set("“”…·—→•"), file.name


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
    text += [("ink", "warnSoft"), ("barInk", "bar"), ("barInk", "barHover"), ("barMuted", "bar")]
    text += [("barMuted", "barHover"), ("barAwayInk", "barAway"), ("barMarkInk", "barMark")]
    text += [("closeInk", "closeHover")]
    shapes = [("accent", "surface"), ("accent", "accentSoft"), ("control", "surface")]
    shapes += [("control", "canvas"), ("warn", "warnSoft"), ("barMark", "bar")]
    theme = shell.window.property("theme")
    # The offscreen platform has no colour scheme to follow.
    for dark in (False, True):
        theme.setProperty("dark", dark)
        for limit, pairs in ((4.5, text), (3.0, shapes)):
            for front, back in pairs:
                assert contrast(front, back) >= limit, (dark, front, back)


def test_bar_opens_pages_with_mouse_and_keyboard(shell: Shell, qtbot: QtBot) -> None:
    window = shell.window
    # AI is off at every start.
    assert not shell.ai_mode and item(shell, "ai_off").property("checked")
    assert not item(shell, "ai_register").isVisible()
    assert item(shell, "source_languages").isVisible()
    click(shell, "nav_about")
    assert item(shell, "nav_about").property("checked")
    assert __version__ in item(shell, "version").property("text")
    assert not item(shell, "source_languages").isVisible()
    # The entries are one stop, and the arrows move only the focus.
    assert item(shell, "nav_about").hasActiveFocus()
    assert not item(shell, "nav_about").property("framed")
    for key, name in (
        (Qt.Key.Key_Left, "nav_settings"),
        (Qt.Key.Key_Left, "nav_glossaries"),
        (Qt.Key.Key_Home, "nav_text"),
        (Qt.Key.Key_Left, "nav_text"),
        (Qt.Key.Key_Right, "nav_files"),
        (Qt.Key.Key_End, "nav_about"),
        (Qt.Key.Key_Right, "nav_about"),
        (Qt.Key.Key_Home, "nav_text"),
        (Qt.Key.Key_Right, "nav_files"),
    ):
        QTest.keyClick(window, key)
        assert item(shell, name).hasActiveFocus() and item(shell, name).property("framed"), name
    assert item(shell, "nav_about").property("checked")
    QTest.keyClick(window, Qt.Key.Key_Return)
    assert item(shell, "nav_files").property("checked")
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert window.activeFocusItem().objectName() == "ai_off"
    QTest.keyClick(window, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
    assert item(shell, "nav_files").hasActiveFocus()


def test_page_shortcuts_wait_for_an_answer(shell: Shell) -> None:
    control = Qt.KeyboardModifier.ControlModifier
    names = ("text", "files", "images", "history", "saved", "glossaries")
    source = shell.translation.source_document
    assert item(shell, "source_text").hasActiveFocus()
    for number, name in reversed(list(enumerate(names, 1))):
        QTest.keyClick(shell.window, Qt.Key(ord(str(number))), control)
        assert item(shell, f"nav_{name}").property("checked")
        # The keys must not reach the text of the page that is gone.
        assert shell.window.activeFocusItem().isVisible(), name
        # Only the Tab key and the pointer open the tooltip of an icon.
        assert not shell.window.activeFocusItem().property("visualFocus")
        assert not source.toPlainText()
        QTest.keyClick(shell.window, Qt.Key.Key_X)
    assert source.toPlainText() == "x"
    shell._ask("Question", "Text", "Accept", lambda _accepted, _option: None)
    QTest.keyClick(shell.window, Qt.Key.Key_2, control)
    assert item(shell, "nav_text").property("checked")


@pytest.mark.parametrize("language", ["en", "uk"])
def test_bar_keeps_room_to_move_the_window(
    qapp: QApplication, shell: Shell, qtbot: QtBot, language: UiLanguage
) -> None:
    bar = item(shell, "window_bar")

    def free() -> float:
        pages, side = item(shell, "page_entries"), item(shell, "side_entries")
        return side.x() - pages.x() - pages.width()

    with interface_language(qapp, language):
        shell._engine.retranslate()
        needed = bar.property("textsWidth")
        for version in ("", "4.7.0"):
            # A new version must not change the entries, only take free room.
            item(shell, "nav_update").setProperty("version", version)
            assert bar.property("textsWidth") == needed
            for width, collapsed in ((needed + 1, False), (needed - 1, True), (640, True)):
                shell.window.setWidth(round(width))
                qtbot.waitUntil(lambda width=width: bar.width() == round(width))
                assert item(shell, "nav_text").property("collapsed") is collapsed
                qtbot.waitUntil(lambda: free() >= 96)
        files = QAccessible.queryAccessibleInterface(item(shell, "nav_files"))
        assert files.text(QAccessible.Text.Name) == ("Files" if language == "en" else "Файли")


def test_dialogs_leave_the_window_buttons_free(shell: Shell, qtbot: QtBot) -> None:
    shell.window.resize(640, 480)
    shell.glossaries.create()
    name = item(shell, "glossary_name")
    qtbot.waitUntil(name.isVisible)
    click(shell, "add_term")
    dialog = shell.window.findChild(QObject, "glossary_dialog")
    assert dialog is not None
    bar = item(shell, "window_bar").height()
    qtbot.waitUntil(lambda: dialog.property("height") > 300)
    assert dialog.property("y") >= bar
    assert dialog.property("y") + dialog.property("height") <= 480


def test_language_bar_follows_the_controller(shell: Shell) -> None:
    source, target = item(shell, "source_languages"), item(shell, "target_languages")
    swap = item(shell, "swap")
    assert source.property("displayText") == "Auto-detect"
    assert target.property("displayText") == "Ukrainian"
    assert not swap.isEnabled()
    shell.translation._show_finished(JobResult("Text", Language.EN))
    assert source.property("sentence") == "Detected: English" and swap.isEnabled()
    click(shell, "swap")
    assert source.property("displayText") == "Ukrainian"
    assert target.property("displayText") == "English"
    assert not source.property("sentence")
    source.forceActiveFocus()
    before = shell.selected_languages
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    assert shell.selected_languages[0] != before[0]
    # A later change from the controller still reaches the picker.
    shell.translation.choose_source("DE")
    assert source.property("displayText") == "German"


def test_status_line_shows_outcomes_and_connection(shell: Shell, qtbot: QtBot) -> None:
    text, details = item(shell, "status_text"), item(shell, "status_details")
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
    assert not item(shell, "add_api_key").isVisible()
    shell.translation._key_helps = shell.translation._can_add_api_key = True
    shell.translation.status_changed.emit()
    with qtbot.waitSignal(shell.settings_requested):
        click(shell, "add_api_key")
    assert not item(shell, "add_api_key").isVisible()


def test_status_line_names_the_service_only_on_its_own_page(shell: Shell) -> None:
    """Each page chooses its service, so Gemini of a file says nothing about an image."""
    details = item(shell, "status_details")
    shell.set_dlx_connection("DLX ready")
    open_page(shell, "files")
    shell.translation.running_page = "files"
    shell.translation._show_provider("cloud_ai")
    assert details.property("text") == "Provider: Gemini"
    for page in ("images", "text"):
        open_page(shell, page)
        assert details.property("text") == ""
    # Other pages have no service, so the line stays as it was.
    open_page(shell, "files")
    open_page(shell, "history")
    assert details.property("text") == "Provider: Gemini"


def test_about_page_copies_diagnostics_and_exits(shell: Shell, qtbot: QtBot) -> None:
    click(shell, "nav_about")
    with qtbot.waitSignal(shell.diagnostics_requested):
        click(shell, "copy_diagnostics")
    shell.diagnostics_finished.emit("Diagnostics copied.")
    message = item(shell, "diagnostics_message")
    assert message.isVisible() and message.property("text") == "Diagnostics copied."
    with qtbot.waitSignal(shell.closed):
        click(shell, "exit")
    assert shell.is_closed and not shell.window.isVisible()


def test_tray_hides_restores_and_exits(
    shell: Shell, qapp: QApplication, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    icon = QPixmap(16, 16)
    icon.fill(Qt.GlobalColor.blue)
    assert shell.tray.enable(QIcon(icon), lambda: 0.0)
    window = shell.window
    # Windows reports both states for a minimized window that was maximized.
    window.showMaximized()
    window.setWindowStates(window.windowStates() | Qt.WindowState.WindowMinimized)
    QTest.qWait(50)
    # Only a visible window has its place in the taskbar.
    assert window.isVisible() and not shell.is_closed
    assert not window.close()
    assert not window.isVisible() and not shell.is_closed
    shell.restore_from_tray()
    assert window.isVisible() and shell.isMaximized()
    assert not window.windowStates() & Qt.WindowState.WindowMinimized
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


def test_a_question_brings_a_minimized_window_back(shell: Shell) -> None:
    shell.window.showMinimized()
    shell._ask("Question", "Text", "Accept", lambda _accepted, _option: None)
    assert not shell.window.windowStates() & Qt.WindowState.WindowMinimized
    shell.answer_question(False, False)


def test_exit_closes_the_popup(shell: Shell, qtbot: QtBot) -> None:
    popup = SelectionController(
        lambda _text, _target, _second: None,
        lambda: "Starting DLX…",
        shell.target_languages,
        shell,
        saved=shell.saved,
        page_language=lambda: Language.UK,
        cooldown_deadline=lambda: 0.0,
        can_open_in_ai=lambda: False,
        dlx_comes_back=lambda: False,
    )
    popup.translate("Text", None, None)
    shell.popup.show(popup)
    assert shell.popup.view is not None and shell.popup.view.window.isVisible()
    with qtbot.waitSignal(shell.closed):
        shell.exit_application()


def test_maximized_state_survives_the_first_show(qtbot: QtBot, tmp_path: Path) -> None:
    shell = Shell(glossary_path=tmp_path / "glossaries.sqlite3")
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
    shell.translation._key_helps = shell.translation._can_add_api_key = True
    shell.show_message("Translation complete. Could not save to history.")
    shell.translation.detected_source = Language.PT
    shell.translation.state_changed.emit()
    text, details = item(shell, "status_text"), item(shell, "status_details")
    # The offscreen platform has only wide placeholder glyphs, so check the shares.
    qtbot.waitUntil(lambda: 0 < details.width() <= 0.35 * 640)
    assert text.width() >= 150
    heading = item(shell, "source_languages")
    assert heading.property("shown") == "Portuguese" and heading.property("note")
    name = QAccessible.queryAccessibleInterface(heading).text(QAccessible.Text.Name)
    assert name == "Source language: Auto-detect. Detected: Portuguese"


@pytest.mark.parametrize("language", ["en", "uk"])
def test_headings_of_the_sheets_leave_each_other_room(
    qapp: QApplication, shell: Shell, qtbot: QtBot, language: UiLanguage
) -> None:
    source, target = item(shell, "source_languages"), item(shell, "target_languages")
    clear, swap = item(shell, "clear_source"), item(shell, "swap")

    def left(control: QQuickItem) -> float:
        return control.mapToScene(QPointF(0, 0)).x()

    def right(control: QQuickItem) -> float:
        return left(control) + control.width()

    shell.translation.replace_text(shell.translation.source_document, "One")
    shell.translation.choose_target("PT-BR")
    shell.translation.detected_source = Language.PT
    shell.translation.state_changed.emit()
    with interface_language(qapp, language):
        shell._engine.retranslate()
        for width in (640, 900, 1100, 1800):
            shell.window.setWidth(width)
            qtbot.waitUntil(lambda width=width: right(target) <= width - 12)
            assert right(source) <= left(clear) and right(clear) <= left(swap)
            assert right(swap) <= left(target)


def test_placement_is_compatible_with_widgets(qtbot: QtBot, shell: Shell) -> None:
    widget = QWidget()
    qtbot.addWidget(widget)
    widget.setGeometry(40, 50, 700, 500)
    widget.show()
    saved = widget.saveGeometry()
    # Up to v4.5.0 the title row stood above the stored place. The outer size stays the same.
    title = widget.geometry().top() - widget.frameGeometry().top()
    assert title > 0
    expected = QRect(40, 50 - title, 700, 500 + title)
    assert read_placement(bytes(saved.data())) == Placement(expected)
    assert shell.restoreGeometry(saved)
    assert shell.normalGeometry() == expected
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
    assert area.contains(fit_to_screen(distant))
    data = write_placement(Placement(distant), distant, distant, screen)
    assert len(data) == len(saved.data())


def test_closed_window_of_an_older_version_keeps_its_outer_size(shell: Shell) -> None:
    normal, usual_title = QRect(40, 60, 700, 500), 31
    for maximized in (False, True):
        # v4.5.0 saved after closing, so the frame has the size of the content.
        data = bytearray(
            write_placement(Placement(normal, maximized), normal, normal, shell.window.screen())
        )
        assert data[4:8] == b"\0\3\0\1"
        assert read_placement(bytes(data)) == Placement(normal, maximized)
        data[7] = 0
        older = read_placement(bytes(data))
        assert older == Placement(normal.adjusted(0, -usual_title, 0, 0), maximized)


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
            # The page saves through the app.
            self.settings_requested.emit()
            assert item(self, "api_key").hasActiveFocus()
            self.settings.edit("retries", 5)
            click(self, "settings_save")
            assert not self.settings.dirty and self.settings.values["retries"] == "5"
            self.window.setGeometry(20, 40, 800, 600)
            self.exit_application()

    monkeypatch.setattr(app, "Shell", RecordedShell)
    settings = Settings(dlx_mode="official_only", selection_hotkey="")
    with ExitStack() as stack:
        assert app._run_window(qapp, settings, stack) == 0
    saved = Settings.load(tmp_path / "settings.json", env_file=None)
    assert saved.target_lang == Language.DE and saved.window_geometry
    assert saved.retries == 5
    placement = read_placement(bytes.fromhex(saved.window_geometry))
    assert placement is not None and placement.normal == QRect(20, 40, 800, 600)
    assert shells[0].status.text == "Add a DeepL API key in Settings"
    assert isinstance(shells[0], QObject)
