"""Show the translation of a selected text in a QML window beside the pointer."""

from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QUrl, Slot
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow

from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.text_panes import attach_document

log = logging.getLogger(__name__)
_WINDOW = Path(__file__).with_name("qml") / "SelectionWindow.qml"
# From the tip of the pointer, so that the pointer covers no text.
_BESIDE, _BELOW = 12, 20
_LIST_HEIGHT, _LIST_GAP = 380, 2
_CORNER_PREFERENCE = 33
_ROUND = 2


def beside(pointer: QPoint, size: QSize, area: QRect, room: int = 0) -> QPoint:
    """Find the place below and right of the pointer, or on its other side, wholly in the area.

    ``room`` is the height that the window can still reach, so that it does not change the side.
    """
    x = pointer.x() + _BESIDE
    if x + size.width() > area.right() + 1:
        x = pointer.x() - _BESIDE - size.width()
    y = pointer.y() + _BELOW
    below, above = area.bottom() + 1 - y, pointer.y() - _BESIDE - area.top()
    if below < max(room, size.height()) and above > below:
        y = pointer.y() - _BESIDE - size.height()
    return inside(QPoint(x, y), size, area)


def inside(place: QPoint, size: QSize, area: QRect) -> QPoint:
    """Move a window wholly into the area. A larger one keeps its upper left corner in sight."""
    return QPoint(
        max(area.left(), min(place.x(), area.right() + 1 - size.width())),
        max(area.top(), min(place.y(), area.bottom() + 1 - size.height())),
    )


def list_place(upper: int, lower: int, area: QRect) -> tuple[int, int]:
    """Find the top and the greatest height of a list for a control between two heights."""
    below = area.bottom() + 1 - lower - _LIST_GAP
    above = upper - _LIST_GAP - area.top()
    if below >= _LIST_HEIGHT or below >= above:
        return lower + _LIST_GAP, min(_LIST_HEIGHT, below)
    height = min(_LIST_HEIGHT, above)
    return upper - _LIST_GAP - height, height


def _round_corners(window: QQuickWindow) -> bool:
    """Ask Windows 11 for round corners and their shadow. Windows 10 has neither."""
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return False
    value = ctypes.c_int(_ROUND)
    result = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(
        ctypes.c_void_p(window.winId()),
        _CORNER_PREFERENCE,
        ctypes.byref(value),
        ctypes.sizeof(value),
    )
    return result == 0


class SelectionWindow(QObject):
    def __init__(self, engine: QQmlEngine, controller: SelectionController) -> None:
        super().__init__()
        self.controller = controller
        # The window stays beside this point until the user moves it.
        self._pointer: QPoint | None = None
        # Before the user took an edge.
        self._size: QSize | None = None
        # The Python wrapper of the window dies with the component.
        self._component = QQmlComponent(engine, QUrl.fromLocalFile(str(_WINDOW)))
        window = self._component.createWithInitialProperties(
            {"controller": controller, "frame": self}
        )
        if not isinstance(window, QQuickWindow):
            raise RuntimeError(self._component.errorString())
        self.window = window
        window.setProperty("rounded", _round_corners(window))
        self._quick_document = attach_document(window, controller.document, "selection")

    def show(self) -> None:
        """Show the window beside the pointer."""
        self._pointer = pointer = QCursor.pos()
        if screen := QGuiApplication.screenAt(pointer):
            self.window.setScreen(screen)
        self.fit()
        self.window.setVisible(True)
        self.activate()

    def activate(self) -> None:
        self.window.raise_()
        self.window.requestActivate()

    @property
    def is_active(self) -> bool:
        return QGuiApplication.focusWindow() is self.window

    @Slot()
    def fit(self) -> None:
        """Give the window the height of its text, and keep it wholly on its screen."""
        window = self.window
        size = window.size()
        area = window.screen().availableGeometry()
        if self._size is None or size == self._size:
            height = max(window.minimumHeight(), round(window.property("wantedHeight")))
            size.setHeight(min(height, area.height()))
            if self._size is not None:
                # This change is not the one of the user.
                self._size = size
        place = (
            beside(self._pointer, size, area, window.property("mostHeight"))
            if self._pointer is not None
            else inside(window.position(), size, area)
        )
        window.setGeometry(QRect(place, size))

    @Slot(float, float, result=QPoint)
    def place_list(self, y: float, height: float) -> QPoint:
        """The top of the list of a control, seen from the control, and its greatest height."""
        upper = self.window.y() + round(y)
        area = self.window.screen().availableGeometry()
        top, most = list_place(upper, upper + round(height), area)
        return QPoint(top - upper, most)

    @Slot()
    def move(self) -> None:
        """Let the pointer move the window."""
        self._pointer = None
        self.window.startSystemMove()

    @Slot(int)
    def resize(self, edges: int) -> None:
        """Let the pointer move edges of the window. Then it keeps its size."""
        self._pointer = None
        self._size = self.window.size()
        self.window.startSystemResize(Qt.Edge(edges))

    def release(self) -> None:
        """Destroy the QML objects before the controller they read and before the engine."""
        # Closing would end the app while the main window is hidden.
        self.window.setVisible(False)
        shiboken6.delete(self.window)
        shiboken6.delete(self._component)
