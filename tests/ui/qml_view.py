"""Find and use the objects of the QML interface."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from dlx_tray.ui.shell import Shell


def item(shell: Shell, name: str) -> QQuickItem:
    found = shell.window.findChild(QQuickItem, name)
    assert found is not None, name
    return found


def click(shell: Shell, name: str, button: Qt.MouseButton = Qt.MouseButton.LeftButton) -> None:
    target = item(shell, name)
    assert target.isVisible() and target.isEnabled(), name
    center = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
    QTest.mouseClick(shell.window, button, Qt.KeyboardModifier.NoModifier, center)
