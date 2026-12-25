"""Check names, clipped texts and the keyboard on every page of the QML window."""

from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QAccessible, QColor
from PySide6.QtQml import QQmlProperty
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import click, item, open_page

from dlx_tray.config import Settings, UiLanguage
from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.picture_text import Paragraph
from dlx_tray.ui.images_page import ReadPicture
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.settings_controller import Credentials, SettingsController
from dlx_tray.ui.shell import Shell


@pytest.fixture(autouse=True)
def screen_reader() -> Iterator[None]:
    """Qt changes some names only while a screen reader runs."""
    QAccessible.setActive(True)
    yield
    QAccessible.setActive(False)


PAGES = ("text", "files", "images", "history", "saved", "glossaries", "settings", "about")


@pytest.fixture
def filled(shell: Shell, qtbot: QtBot, tmp_path: Path) -> Shell:
    """Give every page something to show."""
    glossary = Glossary("Terms", Language.EN, Language.UK)
    GlossaryStore(tmp_path / "glossaries.sqlite3").save(
        glossary, [GlossaryEntry("tide", "приплив")]
    )
    shell.set_settings_source(
        lambda parent: SettingsController(
            Settings(),
            Credentials(api_key="key"),
            save=Mock(return_value=None),
            check_key=Mock(),
            clear_cache=Mock(),
            autostart_registered=False,
            set_autostart=Mock(),
            parent=parent,
        )
    )
    shell.set_history(tmp_path / "history.sqlite3", enabled=True, limit=10)
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=Mock()))
    path = tmp_path / "file.txt"
    path.write_text("One", encoding="utf-8")
    shell.files.open(path)
    qtbot.waitUntil(lambda: shell.files.file is not None and not shell.is_busy)
    shell.window.setProperty("page", 0)
    shell.translation.replace_text(shell.translation.source_document, "One")
    shell.translation._show_finished(JobResult("Один", Language.EN))
    return shell


def _visible(item: QQuickItem) -> Iterator[QQuickItem]:
    yield item
    for child in item.childItems():
        if child.isVisible() and child.width() > 0:
            yield from _visible(child)


def _label(item: QQuickItem) -> str:
    return f"{item.metaObject().className()} {item.objectName()} {item.property('text')}"


def _tab_through(shell: Shell) -> set[QQuickItem]:
    reached: set[QQuickItem] = set()
    for _ in range(100):
        QTest.keyClick(shell.window, Qt.Key.Key_Tab)
        item = shell.window.activeFocusItem()
        if item in reached:
            return reached
        reached.add(item)
    raise AssertionError("Tab never comes back")


@pytest.mark.parametrize("language", ["en", "uk"])
@pytest.mark.parametrize("size", [(1100, 700), (640, 480)])
def test_pages_have_names_fit_and_follow_the_keyboard(
    qapp: QApplication, filled: Shell, language: UiLanguage, size: tuple[int, int]
) -> None:
    window = filled.window
    window.resize(*size)
    with interface_language(qapp, language):
        filled._engine.retranslate()
        for number, page in enumerate((*PAGES, "read image")):
            if page == "read image":
                filled.images._show("text", ReadPicture((Paragraph("One"),)))
                number = PAGES.index("images")
            window.setProperty("page", number)
            # The bar has one stop: the entry with the focus, or else the current one.
            window.activeFocusItem().setFocus(False)
            QTest.qWait(100)
            items = list(_visible(window.contentItem()))
            for shown in items:
                painted = shown.property("paintedWidth")
                if shown.inherits("QQuickText") and shown.property("text"):
                    assert painted <= shown.width() + 2, (page, _label(shown))
            stops = {shown for shown in items if shown.activeFocusOnTab() and shown.isEnabled()}
            for stop in stops:
                interface = QAccessible.queryAccessibleInterface(stop)
                text = QAccessible.Text
                # Qt gives no name of a password field.
                kind = text.Description if interface.state().passwordEdit else text.Name
                assert interface.text(kind), (page, _label(stop))
            missed = stops - _tab_through(filled)
            assert not missed, (page, [_label(stop) for stop in missed])
    filled.files.unsaved = False


def _overflow(item: QQuickItem, limit: float) -> Iterator[str]:
    """Find items that reach over the right edge of the clipped view that contains them."""
    if item.clip():
        limit = min(limit, item.mapToScene(QPointF(item.width(), 0)).x())
    for child in item.childItems():
        if child.isVisible() and child.width() > 0:
            if child.mapToScene(QPointF(child.width(), 0)).x() > limit + 1:
                yield _label(child)
            else:
                yield from _overflow(child, limit)


@pytest.mark.parametrize("language", ["en", "uk"])
def test_settings_fit_every_window_width(
    qapp: QApplication, filled: Shell, language: UiLanguage
) -> None:
    window = filled.window
    problems: dict[str, list[int]] = {}
    with interface_language(qapp, language):
        filled._engine.retranslate()
        window.setProperty("page", PAGES.index("settings"))
        for width in range(640, 1240, 40):
            window.resize(width, 700)
            QTest.qWait(20)
            for label in _overflow(window.contentItem(), width):
                problems.setdefault(label, []).append(width)
    filled.files.unsaved = False
    assert not problems


def test_contrast_theme_uses_the_system_colours(qapp: QApplication, shell: Shell) -> None:
    theme = shell.window.property("theme")
    colour: Callable[[str], QColor] = theme.property
    assert colour("ink") != colour("control")
    theme.setProperty("contrast", True)
    system = qapp.palette()
    for name in ("ink", "muted", "control", "line", "warn", "danger"):
        assert colour(name) == system.windowText().color(), name
    for name in ("canvas", "surface", "sunken", "accentSoft"):
        assert colour(name) == system.window().color(), name
    assert colour("accent") == system.highlight().color()
    assert colour("accentInk") == system.highlightedText().color()


def test_contrast_theme_shows_the_current_choice(shell: Shell, qtbot: QtBot) -> None:
    window = shell.window
    window.property("theme").setProperty("contrast", True)
    picker = item(shell, "target_languages")
    picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(window.isActive)
    QTest.keyClick(window, Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: picker.property("down") or picker.property("popup").property("opened"))
    QTest.qWait(100)
    before = window.grabWindow()
    highlighted = picker.property("highlightedIndex")
    QTest.keyClick(window, Qt.Key.Key_Up)
    assert picker.property("highlightedIndex") != highlighted
    QTest.qWait(100)
    assert window.grabWindow() != before


def test_contrast_theme_frames_the_selected_row(filled: Shell, qtbot: QtBot) -> None:
    window = filled.window
    window.property("theme").setProperty("contrast", True)
    click(filled, "nav_glossaries")
    qtbot.waitUntil(lambda: item(filled, "glossary_title").property("text") == "Terms")
    rows = [
        entry
        for entry in _visible(item(filled, "glossary_list_view"))
        if entry.property("current") and entry.property("label") is not None
    ]
    assert rows
    assert all(QQmlProperty.read(row, "border.width") == 2 for row in rows)
    filled.files.unsaved = False


def _open_glossary(shell: Shell, qtbot: QtBot) -> None:
    open_page(shell, "glossaries")
    row = item(shell, "glossary_list_view").mapToScene(QPointF(20, 20)).toPoint()
    qtbot.waitUntil(lambda: item(shell, "glossary_list_view").property("count") == 1)
    QTest.qWait(50)
    QTest.mouseClick(shell.window, Qt.MouseButton.LeftButton, pos=row)
    qtbot.waitUntil(item(shell, "glossary_delete").isEnabled)


def test_only_the_keyboard_frames_the_focused_control(filled: Shell, qtbot: QtBot) -> None:
    window = filled.window

    def frame(name: str) -> int:
        owner = item(filled, name)
        background = owner.property("background") or owner
        return QQmlProperty.read(background, "border.width")

    def tab(*, back: bool = False) -> None:
        QTest.keyClick(window, Qt.Key.Key_Backtab if back else Qt.Key.Key_Tab)

    click(filled, "result_text")
    assert item(filled, "result_text").hasActiveFocus()
    assert not item(filled, "result_text_focus").isVisible()
    tab()
    tab(back=True)
    assert item(filled, "result_text_focus").isVisible()
    # A click also takes away the frame of a control that already has the focus.
    click(filled, "result_text")
    assert not item(filled, "result_text_focus").isVisible()

    _open_glossary(filled, qtbot)
    assert item(filled, "glossary_list_view").hasActiveFocus() and frame("glossary_list") == 0
    tab()
    tab(back=True)
    assert frame("glossary_list") == 2

    open_page(filled, "settings")
    click(filled, "selection_hotkey")
    assert item(filled, "selection_hotkey").hasActiveFocus()
    assert frame("selection_hotkey") == 1
    tab()
    tab(back=True)
    assert frame("selection_hotkey") == 2
    click(filled, "selection_hotkey")
    assert frame("selection_hotkey") == 1


def test_dialogs_frame_their_first_control_only_for_the_keyboard(
    filled: Shell, qtbot: QtBot
) -> None:
    window = filled.window
    theme = window.property("theme")

    def frame() -> int:
        return QQmlProperty.read(
            item(filled, "glossary_name").property("background"), "border.width"
        )

    def open_and_close(opener: str, *, by_click: bool) -> None:
        if by_click:
            click(filled, opener)
        else:
            item(filled, opener).forceActiveFocus()
            QTest.keyClick(window, Qt.Key.Key_Tab)
            QTest.keyClick(window, Qt.Key.Key_Backtab)
            QTest.keyClick(window, Qt.Key.Key_Space)
        qtbot.waitUntil(item(filled, "glossary_name").hasActiveFocus)
        assert frame() == (1 if by_click else 2)
        QTest.keyClick(window, Qt.Key.Key_Escape)
        qtbot.waitUntil(item(filled, opener).isEnabled)

    _open_glossary(filled, qtbot)
    for opener in ("glossary_create", "glossary_edit"):
        for by_click in (True, False, True):
            open_and_close(opener, by_click=by_click)

    click(filled, "glossary_delete")
    cancel = item(filled, "question_cancel")
    qtbot.waitUntil(cancel.hasActiveFocus)
    assert not theme.property("showsFocus")
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert theme.property("showsFocus")


def test_a_context_menu_brings_no_frame(filled: Shell, qtbot: QtBot) -> None:
    result = item(filled, "result_text")
    click(filled, "result_text", Qt.MouseButton.RightButton)
    qtbot.waitUntil(lambda: not result.hasActiveFocus())
    QTest.keyClick(filled.window, Qt.Key.Key_Escape)
    qtbot.waitUntil(result.hasActiveFocus)
    assert not item(filled, "result_text_focus").isVisible()


def test_screen_readers_hear_the_chosen_language(shell: Shell) -> None:
    picker = item(shell, "target_languages")

    def name() -> str:
        return QAccessible.queryAccessibleInterface(picker).text(QAccessible.Text.Name)

    assert name() == "Target language: Ukrainian"
    shell.translation.choose_target("DE")
    assert name() == "Target language: German"
