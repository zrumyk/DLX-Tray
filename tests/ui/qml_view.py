"""Find and use the objects of the QML interface."""

from pathlib import Path

from PySide6.QtCore import QMetaObject, QObject, QPointF, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from dlx_tray.ui.shell import Shell


def item(shell: Shell, name: str) -> QQuickItem:
    found = shell.window.findChildren(QQuickItem, name)
    assert found, name
    # Two pages can show the same part, but never at the same time.
    return next((candidate for candidate in found if candidate.isVisible()), found[0])


def click(shell: Shell, name: str, button: Qt.MouseButton = Qt.MouseButton.LeftButton) -> None:
    target = item(shell, name)
    assert target.isVisible() and target.isEnabled(), name
    center = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
    QTest.mouseClick(shell.window, button, Qt.KeyboardModifier.NoModifier, center)


def choose_file(shell: Shell, dialog: str, path: Path) -> None:
    """Accept a file dialog, which the offscreen platform cannot show."""
    found = shell.window.findChild(QObject, dialog)
    assert found is not None
    found.setProperty("selectedFile", QUrl.fromLocalFile(str(path)))
    QMetaObject.invokeMethod(found, "accepted")
