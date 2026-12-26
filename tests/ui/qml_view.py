"""Find and use the objects of the QML interface."""

from collections.abc import Callable, Iterator
from pathlib import Path

from PySide6.QtCore import QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from dlx_tray.ui.settings_page import SettingsPage
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text


def item(shell: Shell, name: str) -> QQuickItem:
    found = shell.window.findChildren(QQuickItem, name)
    assert found, name
    # Two pages can show the same part, but never at the same time.
    return next((candidate for candidate in found if candidate.isVisible()), found[0])


def click(shell: Shell, name: str, button: Qt.MouseButton = Qt.MouseButton.LeftButton) -> None:
    target = item(shell, name)
    assert target.isVisible() and target.isEnabled(), name
    QTest.mouseClick(shell.window, button, Qt.KeyboardModifier.NoModifier, _center(target))


def _center(target: QQuickItem) -> QPoint:
    """The layouts of a page that has just appeared get their places with the next frame."""
    parents = [target]
    while parent := parents[-1].parentItem():
        parents.append(parent)
    for parent in reversed(parents):
        parent.ensurePolished()
    return target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()


def use_ai(shell: Shell, enabled: bool = True) -> None:
    """Switch the open page between AI and the standard translation."""
    click(shell, "ai_on" if enabled else "ai_off")


def click_more(shell: Shell, name: str) -> None:
    """Use one of the choices for AI that stand behind their own button."""
    click(shell, "ai_more")
    QTest.qWait(30)
    click(shell, name)
    if item(shell, "ai_more_panel_content").isVisible():
        QTest.keyClick(shell.window, Qt.Key.Key_Escape)


def list_item(shell: Shell, view: str, name: str) -> QQuickItem:
    """Find a part of a row. A Repeater owns its rows only visually."""

    def search(parent: QQuickItem) -> Iterator[QQuickItem]:
        for child in parent.childItems():
            if child.objectName() == name:
                yield child
            yield from search(child)

    return next(search(item(shell, view)))


def click_item(shell: Shell, target: QQuickItem) -> None:
    assert target.isVisible() and target.isEnabled()
    QTest.mouseClick(shell.window, Qt.MouseButton.LeftButton, pos=_center(target))


def drag(shell: Shell, name: str, distance: int) -> None:
    """Drag a border to the side in two steps."""
    target = item(shell, name)
    assert target.isVisible(), name
    start = target.mapToScene(QPointF(target.width() / 2, target.height() / 3)).toPoint()
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(shell.window, left, pos=start)
    for step in (distance // 2, distance):
        QTest.mouseMove(shell.window, start + QPoint(step, 0))
        QTest.qWait(20)
    QTest.mouseRelease(shell.window, left, pos=start + QPoint(distance, 0))


def choose_file(shell: Shell, dialog: str, path: Path) -> None:
    """Accept a file dialog, which the offscreen platform cannot show."""
    found = shell.window.findChild(QObject, dialog)
    assert found is not None
    found.setProperty("selectedFile", QUrl.fromLocalFile(str(path)))
    QMetaObject.invokeMethod(found, "accepted")


def type_text(shell: Shell, name: str, text: str) -> None:
    """Replace the text of a field like a user would."""
    field = item(shell, name)
    field.setProperty("text", text)
    QMetaObject.invokeMethod(field, "textEdited")


def press_keys(shell: Shell, text: str) -> None:
    """Type lowercase ASCII letters and spaces into the focused field."""
    for character in text:
        QTest.keyClick(shell.window, Qt.Key(ord(character.upper())))


def open_page(shell: Shell, name: str) -> None:
    click(shell, f"nav_{name}")
    # The new page needs a frame to put its parts in place.
    QTest.qWait(50)


def write(shell: Shell, text: str) -> None:
    """Replace the text to translate."""
    shell.translation.source_document.setPlainText(text)


def file_result(shell: Shell) -> str:
    """The finished translation of the open file. The page shows only that it is ready."""
    done = shell.files._translated
    return done.result.preview.text if done is not None else ""


def result(shell: Shell) -> str:
    """The translation on the open page."""
    if shell.translation.in_file:
        return file_result(shell)
    return document_text(shell.translation.result_document)


def translate(shell: Shell, qtbot: QtBot, name: str = "translate", *, timeout: int = 5000) -> None:
    click(shell, name)
    assert shell.is_busy
    qtbot.waitUntil(lambda: not shell.is_busy, timeout=timeout)


def edit_settings(shell: Shell, edit: Callable[[SettingsPage], None], *, save: bool = True) -> None:
    """Change values on the settings page, then return to the text."""
    open_page(shell, "settings")
    page = shell.settings
    edit(page)
    if save:
        click(shell, "settings_save")
        assert not page.dirty, page.message
    else:
        page.discard()
    open_page(shell, "text")
