"""The animations, with the setting of Windows on. They must end by themselves and delay nothing."""

from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import choose_file, click, item, write

from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.core.pipeline import JobResult
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.ui import motion
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import FileJobResult


@pytest.fixture
def still(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """Replaces the fixture that turns the animations off."""

    def animate(enabled: bool) -> None:
        monkeypatch.setattr(motion, "animations_enabled", lambda: enabled)

    animate(True)
    return animate


@pytest.fixture
def moving(shell: Shell, qtbot: QtBot) -> Shell:
    assert shell.animated and shell.window.property("theme").property("animated")
    QTest.qWait(250)
    return shell


def _mark(shell: Shell) -> QQuickItem:
    return item(shell, "page_mark")


def _place(shell: Shell, name: str) -> float:
    return item(shell, name).mapToScene(item(shell, name).boundingRect().topLeft()).x() + 10


def test_the_mark_travels_and_keys_work_meanwhile(moving: Shell, qtbot: QtBot) -> None:
    shell, start = moving, _mark(moving).x()
    assert start == _place(shell, "nav_text")
    click(shell, "nav_glossaries")
    # The page is there at once, only its picture is still appearing.
    assert item(shell, "glossaries_empty").isVisible() or shell.glossaries.library.is_busy
    QTest.qWait(40)
    assert start < _mark(shell).x() < _place(shell, "nav_glossaries")
    click(shell, "nav_text")
    item(shell, "source_text").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_A)
    assert shell.translation.source_document.toPlainText() == "a"
    qtbot.waitUntil(lambda: _mark(shell).x() == start)
    # Another width of the window takes the mark along without an animation.
    click(shell, "nav_saved")
    QTest.qWait(250)
    shell.window.resize(660, 600)
    QTest.qWait(1)
    assert _mark(shell).x() == _place(shell, "nav_saved")


def test_an_idle_window_draws_nothing(moving: Shell, qtbot: QtBot) -> None:
    shell = moving
    click(shell, "nav_settings")
    QTest.qWait(400)
    frames: list[int] = []
    shell.window.frameSwapped.connect(lambda: frames.append(1))
    QTest.qWait(400)
    assert not frames


def test_a_new_part_of_the_translation_appears(moving: Shell, qtbot: QtBot) -> None:
    shell, pane = moving, item(moving, "result_pane")
    write(shell, "One")
    shell.translation._append_result("First\n\n")
    qtbot.waitUntil(lambda: pane.property("covered"))
    # The text itself is complete at once, for copying and for screen readers.
    assert shell.translation.result_document.toPlainText() == "First\n\n"
    qtbot.waitUntil(lambda: not pane.property("covered"))
    shell.translation._append_result("First\n\n" + "Long text. " * 6000)
    QTest.qWait(20)
    assert not pane.property("covered")


@pytest.mark.parametrize("animated", [True, False])
def test_the_copy_button_tells_and_keeps_its_width(
    shell: Shell, qtbot: QtBot, still: Callable[[bool], None], animated: bool
) -> None:
    still(animated)
    shell._read_motion()
    write(shell, "One")
    shell.translation._show_finished(JobResult("Eins", Language.EN))
    button = item(shell, "copy_result")
    QTest.qWait(50)
    width = button.width()
    click(shell, "copy_result")
    QTest.qWait(10)
    assert button.property("text") == "Copied" and button.width() == width
    qtbot.waitUntil(lambda: button.property("text") == "Copy", timeout=3000)
    assert button.width() == width


def test_a_file_appears_and_waiting_moves(moving: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    shell, path = moving, tmp_path / "notes.txt"
    path.write_text("One", encoding="utf-8")
    choose_file(shell, "open_dialog", path)
    qtbot.waitUntil(lambda: shell.files.file is not None and not shell.is_busy)
    card = item(shell, "file_name").parentItem().parentItem()
    art = next(c for c in card.childItems() if c.metaObject().className() == "QQuickLoader")
    qtbot.waitUntil(lambda: art.opacity() == 1 and art.scale() == 1)
    shell.translation._show_finished(FileJobResult(JobResult("Eins", Language.EN), ("Eins",)))
    assert item(shell, "result_name").isVisible()


def test_the_setting_of_windows_is_read_again(
    shell: Shell, qtbot: QtBot, still: Callable[[bool], None]
) -> None:
    assert shell.animated
    still(False)
    QTest.qWait(10)
    shell.window.activeChanged.emit()
    assert not shell.animated and not shell.window.property("theme").property("animated")
    click(shell, "nav_about")
    QTest.qWait(1)
    # Everything is at its end at once.
    assert _mark(shell).x() == _place(shell, "nav_about")


@pytest.fixture
def panel(moving: Shell, qtbot: QtBot, tmp_path: Path) -> QObject:
    """The glossary panel right after the click that opens it."""
    store = GlossaryStore(tmp_path / "glossaries.sqlite3")
    store.save(Glossary("Sea", Language.EN, Language.UK), [GlossaryEntry("tide", "приплив")])
    write(moving, "One")
    click(moving, "glossary_button")
    panel = moving.window.findChild(QObject, "glossary_panel")
    assert isinstance(panel, QObject) and panel.property("visible")
    return panel


def test_a_closing_panel_leaves_the_focus_where_the_user_goes(
    moving: Shell, panel: QObject, qtbot: QtBot
) -> None:
    shell, source = moving, item(moving, "source_text")
    # A key counts from the first moment, also while the panel is opening.
    assert item(shell, "glossary_switch").hasActiveFocus()
    QTest.qWait(250)
    click(shell, "source_text")
    QTest.qWait(200)
    assert not panel.property("visible") and source.hasActiveFocus()
    click(shell, "glossary_button")
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert not panel.property("visible")
    # The button opens the panel again at once.
    click(shell, "glossary_button")
    assert panel.property("visible")
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    QTest.keyClick(shell.window, Qt.Key.Key_4, Qt.KeyboardModifier.ControlModifier)
    assert shell.window.property("page") == 3
    QTest.qWait(200)
    focused = shell.window.activeFocusItem()
    assert focused is None or focused.isVisible()


def test_a_term_can_be_added_while_the_panel_opens(
    moving: Shell, panel: QObject, qtbot: QtBot
) -> None:
    click(moving, "glossary_add_term")
    term = item(moving, "new_term")
    assert term.hasActiveFocus()
    QTest.qWait(250)
    assert term.hasActiveFocus()


def test_typing_goes_on_right_after_the_context_menu(moving: Shell, qtbot: QtBot) -> None:
    shell, source = moving, item(moving, "source_text")
    write(shell, "One")
    source.forceActiveFocus()
    place = source.mapToScene(source.boundingRect().topLeft()).toPoint() + QPoint(20, 20)
    QTest.mouseClick(shell.window, Qt.MouseButton.RightButton, pos=place)
    QTest.qWait(30)
    assert not source.hasActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    QTest.keyClick(shell.window, Qt.Key.Key_A)
    assert "a" in shell.translation.source_document.toPlainText()


def test_a_list_opens_again_right_after_a_choice(moving: Shell, qtbot: QtBot) -> None:
    shell, picker = moving, item(moving, "target_languages")
    picker.forceActiveFocus()
    before = picker.property("currentIndex")
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    chosen = picker.property("currentIndex")
    assert chosen != before
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    # It stays pressed while its list is open.
    assert picker.property("down")
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert picker.property("currentIndex") == chosen


def test_a_second_file_of_the_same_kind_appears_too(
    moving: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    shell = moving
    for name in ("one.txt", "two.txt"):
        (tmp_path / name).write_text("One", encoding="utf-8")
    choose_file(shell, "open_dialog", tmp_path / "one.txt")
    # The name appears a moment before the end of the reading, which refuses another file.
    qtbot.waitUntil(lambda: shell.files.file_name == "one.txt" and not shell.is_busy)
    card = item(shell, "file_name").parentItem().parentItem()
    art = next(c for c in card.childItems() if c.metaObject().className() == "QQuickLoader")
    QTest.qWait(400)
    assert art.opacity() == 1
    shades: list[float] = []
    art.opacityChanged.connect(lambda: shades.append(art.opacity()))
    choose_file(shell, "open_dialog", tmp_path / "two.txt")
    qtbot.waitUntil(lambda: item(shell, "file_name").property("text") == "two.txt")
    QTest.qWait(400)
    assert min(shades) < 1 and art.opacity() == 1

    # The translation does not blink with another name.
    shell.translation._show_finished(FileJobResult(JobResult("Eins", Language.EN), ("Eins",)))
    QTest.qWait(400)
    card = item(shell, "result_name").parentItem().parentItem()
    art = next(c for c in card.childItems() if c.metaObject().className() == "QQuickLoader")
    shades.clear()
    art.opacityChanged.connect(lambda: shades.append(art.opacity()))
    before = item(shell, "result_name").property("text")
    card.setProperty("name", "Another name.txt")
    QTest.qWait(100)
    assert before != "Another name.txt" and not shades and art.opacity() == 1


def test_a_part_that_goes_on_in_a_line_hides_no_old_words(moving: Shell, qtbot: QtBot) -> None:
    shell, pane = moving, item(moving, "result_pane")
    write(shell, "One")
    shell.translation._append_result("First")
    qtbot.waitUntil(lambda: pane.property("covered"))
    qtbot.waitUntil(lambda: not pane.property("covered"))
    shell.translation._append_result("First and more\n\nSecond")
    qtbot.waitUntil(lambda: pane.property("covered"))
    text = item(shell, "result_text")
    line = text.property("cursorRectangle").height()
    assert pane.property("coveredFrom") >= line
