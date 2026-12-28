"""Show the tray icon with its menu and a status tooltip, and keep the pause of the shortcuts."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from dlx_tray import APP_NAME
from dlx_tray.core.retry import whole_seconds
from dlx_tray.ui.translation_controller import TranslationController


class Tray(QObject):
    """What the app keeps in the tray. Windows can have no place for the icon."""

    restore_requested = Signal()
    capture_requested = Signal()
    pause_changed = Signal()

    def __init__(
        self, translation: TranslationController, exit_action: QAction, parent: QObject
    ) -> None:
        super().__init__(parent)
        self._translation = translation
        self._exit_action = exit_action
        self._icon: TrayIcon | None = None
        # What the tooltip says about DLX, which the shortcut for a selection needs.
        self.selection_status = ""
        # Until the user takes the pause away or the app ends.
        self.paused = False

    def enable(self, icon: QIcon, cooldown_deadline: Callable[[], float]) -> bool:
        """Show the icon and return whether there is one."""
        if not QSystemTrayIcon.isSystemTrayAvailable() or icon.isNull():
            return False
        self._icon = TrayIcon(
            icon,
            self._translation,
            self._exit_action,
            cooldown_deadline,
            lambda: self.selection_status,
            self,
        )
        self._icon.restore_requested.connect(self.restore_requested)
        self._icon.capture_requested.connect(self.capture_requested)
        self._icon.pause_requested.connect(self.pause)
        self._icon.update_tooltip()
        self._icon.show()
        return True

    @property
    def is_available(self) -> bool:
        """Whether the window can hide, because the icon brings it back."""
        return self._icon is not None and QSystemTrayIcon.isSystemTrayAvailable()

    def set_capture_shortcut(self, shortcut: str) -> None:
        if self._icon is not None:
            self._icon.set_capture_shortcut(shortcut)

    @Slot(bool)
    def pause(self, paused: bool) -> None:
        """Leave the shortcuts to other apps, or take them back."""
        self.paused = paused
        self.pause_changed.emit()

    def stop(self) -> None:
        if self._icon is not None:
            self._icon.stop()


class TrayIcon(QSystemTrayIcon):
    restore_requested = Signal()
    capture_requested = Signal()
    # Whether the user pauses the shortcuts.
    pause_requested = Signal(bool)

    def __init__(
        self,
        icon: QIcon,
        translation: TranslationController,
        exit_action: QAction,
        cooldown_deadline: Callable[[], float],
        selection_status: Callable[[], str],
        parent: QObject,
    ) -> None:
        super().__init__(icon, parent)
        self._translation = translation
        self._cooldown_deadline = cooldown_deadline
        self._selection_status = selection_status
        # A tray menu has no widget parent, so keep it alive here.
        self._menu = QMenu()
        self._menu.addAction(self.tr("Show DLX Tray"), self.restore_requested.emit)
        self._menu.addSeparator()
        self._capture = self._menu.addAction("", self.capture_requested.emit)
        self.set_capture_shortcut("")
        self._pause = self._menu.addAction(self.tr("Pause shortcuts"))
        self._pause.setCheckable(True)
        self._pause.toggled.connect(self._show_pause)
        self._pause.toggled.connect(self.pause_requested)
        self._menu.addSeparator()
        self._menu.addAction(exit_action)
        self._normal = icon
        self.setContextMenu(self._menu)
        self.activated.connect(self._activated)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update_tooltip)
        self._timer.start(1000)

    def set_capture_shortcut(self, shortcut: str) -> None:
        text = self.tr("Translate a part of the screen")
        self._capture.setText(f"{text}\t{shortcut}" if shortcut else text)

    @Slot(bool)
    def _show_pause(self, paused: bool) -> None:
        self.setIcon(_paused(self._normal) if paused else self._normal)
        self.update_tooltip()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    @Slot(QSystemTrayIcon.ActivationReason)
    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_requested.emit()

    @Slot()
    def update_tooltip(self) -> None:
        cooldown = self._cooldown_deadline() - monotonic()
        wait = (
            self.tr("DLX cooldown: {seconds} s").format(seconds=whole_seconds(cooldown))
            if cooldown > 0
            else self._translation.retry_text
        )
        status = self._translation.shown_status
        hotkey = self._selection_status()
        if self._pause.isChecked():
            selection = self.tr("Shortcuts are paused")
        elif hotkey and hotkey != status:
            selection = self.tr("Selection hotkey: {status}").format(status=hotkey)
        else:
            selection = ""
        provider = self._translation.provider_text
        tooltip = "\n".join(filter(None, (APP_NAME, wait, provider, status, selection)))
        if self.toolTip() != tooltip:
            self.setToolTip(tooltip)


def _paused(icon: QIcon) -> QIcon:
    """Pale, with the sign of a pause in a corner."""
    result = QIcon()
    for size in (16, 20, 24, 32, 48):
        picture = QPixmap(size, size)
        picture.fill(Qt.GlobalColor.transparent)
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(0.55)
        icon.paint(painter, picture.rect())
        painter.setOpacity(1)
        # 60% of the icon, so that both bars are clear at 16 pixels.
        side = size * 0.6
        corner = size - side
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#F2C063"))
        painter.drawEllipse(QRectF(corner, corner, side, side))
        painter.setBrush(QColor("#12201D"))
        for x in (0.28, 0.56):
            painter.drawRect(
                QRectF(corner + side * x, corner + side * 0.27, side * 0.16, side * 0.46)
            )
        painter.end()
        result.addPixmap(picture)
    return result
