"""Show the tray icon with its menu and a status tooltip."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from dlx_tray import APP_NAME
from dlx_tray.core.retry import whole_seconds
from dlx_tray.ui.translation_controller import TranslationController


class TrayIcon(QSystemTrayIcon):
    restore_requested = Signal()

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
        self._menu.addAction(exit_action)
        self.setContextMenu(self._menu)
        self.activated.connect(self._activated)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update_tooltip)
        self._timer.start(1000)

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
        status = self._translation.connection_status
        hotkey = self._selection_status()
        selection = (
            self.tr("Selection hotkey: {status}").format(status=hotkey)
            if hotkey and hotkey != status
            else ""
        )
        provider = self._translation.provider_text
        tooltip = "\n".join(filter(None, (APP_NAME, wait, provider, status, selection)))
        if self.toolTip() != tooltip:
            self.setToolTip(tooltip)
