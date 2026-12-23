"""Show the translation of a selected text in a QML window above other apps."""

from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow

from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.text_panes import attach_document

_WINDOW = Path(__file__).with_name("qml") / "SelectionWindow.qml"


class SelectionWindow(QObject):
    def __init__(self, engine: QQmlEngine, controller: SelectionController) -> None:
        super().__init__()
        self.controller = controller
        # The Python wrapper of the window dies with the component.
        self._component = QQmlComponent(engine, QUrl.fromLocalFile(str(_WINDOW)))
        window = self._component.createWithInitialProperties({"controller": controller})
        if not isinstance(window, QQuickWindow):
            raise RuntimeError(self._component.errorString())
        self.window = window
        self._quick_document = attach_document(window, controller.document, "selection")

    def show(self) -> None:
        """Show the window in the middle of the screen with the pointer."""
        window = self.window
        if screen := QGuiApplication.screenAt(QCursor.pos()):
            area = screen.availableGeometry()
            window.setScreen(screen)
            window.setPosition(
                area.center() - window.geometry().translated(-window.position()).center()
            )
        window.setVisible(True)
        self.activate()

    def activate(self) -> None:
        self.window.raise_()
        self.window.requestActivate()

    def release(self) -> None:
        """Destroy the QML objects before the controller they read and before the engine."""
        # Closing would end the app while the main window is hidden.
        self.window.setVisible(False)
        shiboken6.delete(self.window)
        shiboken6.delete(self._component)
