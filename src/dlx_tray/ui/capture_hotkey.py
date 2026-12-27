"""Start a screen capture from any app, and stop it with Escape."""

from __future__ import annotations

import sys
from collections.abc import Iterable

from PySide6.QtCore import QObject, Qt, Signal, Slot

if sys.platform == "win32":
    from dlx_tray.ui import _win32_hotkey as native


class CaptureHotkey(QObject):
    requested = Signal()
    cancelled = Signal()
    accepted = Signal()
    repeated = Signal()
    # The hook calls from its own thread.
    _pressed = Signal(object, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._hook: native.CaptureHook | None = None
        self._generation = object()
        self._paused = False
        self._ignored: frozenset[str] = frozenset()
        self._showing = False
        self._pressed.connect(self._report, Qt.ConnectionType.QueuedConnection)

    def configure(self, shortcut: str) -> bool:
        self.stop()
        if sys.platform != "win32" or not shortcut:
            return True
        generation = self._generation
        self._hook = native.CaptureHook(
            shortcut, lambda action: self._pressed.emit(generation, action)
        )
        self._hook.paused = self._paused
        self._hook.ignored = self._ignored
        self._hook.showing = self._showing
        return self._hook.start()

    def set_ignored(self, programs: Iterable[str]) -> None:
        """Leave the shortcut to these programs."""
        self._ignored = frozenset(programs)
        if self._hook is not None:
            self._hook.ignored = self._ignored

    def set_paused(self, paused: bool) -> None:
        """Leave the shortcut to other apps, for example while a dialog waits for an answer."""
        self._paused = paused
        if self._hook is not None:
            self._hook.paused = paused

    def set_capturing(self, capturing: bool) -> None:
        """Windows can keep the focus in another app, so the hook also catches the keys."""
        if self._hook is not None:
            self._hook.capturing = capturing

    def set_showing(self, showing: bool) -> None:
        """Catch Escape in every app while a translation lies over the screen."""
        self._showing = showing
        if self._hook is not None:
            self._hook.showing = showing

    @Slot()
    def stop(self) -> None:
        self._generation = object()
        if self._hook is not None:
            self._hook.stop()
            self._hook = None

    @Slot(object, str)
    def _report(self, generation: object, action: str) -> None:
        if generation is not self._generation:
            return
        if action == "cancel":
            self.cancelled.emit()
        elif action == "accept":
            self.accepted.emit()
        elif action == "repeat":
            self.repeated.emit()
        elif not self._paused:
            self.requested.emit()
