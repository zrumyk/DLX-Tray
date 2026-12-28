"""Own both global shortcuts and connect them with the window."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QObject, Slot

from dlx_tray.config import Settings
from dlx_tray.ui.capture_hotkey import CaptureHotkey
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.text_insertion import TextInsertion

if TYPE_CHECKING:
    from dlx_tray.ui._win32_hotkey import Source


class Shortcuts(QObject):
    """The shortcuts for a selected text and for a part of the screen."""

    def __init__(self, window: Shell, *, supported: bool) -> None:
        super().__init__(window)
        self._window = window
        # Only the Windows platform of Qt has keys to catch.
        self._supported = supported
        # What Settings wanted last, also if Windows refused it.
        self._wanted: tuple[str, str] | None = None
        self._selection = SelectionHotkey(self)
        self._selection.selection_ready.connect(window.translate_selection)
        self._insertion = TextInsertion(self)
        self._insertion.ended.connect(window.popup.insertion_ended)
        self._insertion.finished.connect(self._window_changed)
        window.popup.insert_requested.connect(self._insert)
        window.popup.insert_cancelled.connect(self._insertion.cancel)
        self._capture = capture = CaptureHotkey(self)
        capture.requested.connect(window.capture_from_hotkey)
        capture.cancelled.connect(window.escape_pressed)
        capture.repeated.connect(window.capture.select_last)
        capture.accepted.connect(window.capture.select_monitor)
        window.dialog_changed.connect(self._window_changed)
        window.screen_translation.active_changed.connect(self._showing_changed)
        window.closed.connect(self.stop)

    def apply(self, settings: Settings) -> None:
        """Follow the settings. A shortcut that did not change keeps its hook."""
        self._selection.set_ignored(settings.ignored_apps)
        self._capture.set_ignored(settings.ignored_apps)
        selection, capture = wanted = settings.selection_hotkey, settings.usable_capture_hotkey
        before, self._wanted = self._wanted, wanted
        if before is None or before[0] != selection:
            self._configure_selection(selection)
        if before is None or before[1] != capture:
            self._configure_capture(capture)

    def _configure_selection(self, shortcut: str) -> None:
        if self._supported and not self._selection.configure(shortcut):
            self._window.show_message(
                QCoreApplication.translate("Startup", "Could not enable the selection hotkey.")
            )

    def _configure_capture(self, shortcut: str) -> None:
        if self._supported and not self._capture.configure(shortcut):
            shortcut = ""
            self._window.show_message(
                QCoreApplication.translate("Startup", "Could not enable the screen capture hotkey.")
            )
        # The interface names only a shortcut that works.
        self._window.images.set_shortcut(shortcut)
        self._window.tray.set_capture_shortcut(shortcut)

    @Slot()
    def _window_changed(self) -> None:
        window = self._window
        # A copy for another text would get into the way of the insertion.
        self._selection.set_paused(window.shortcuts_blocked or self._insertion.is_running)
        self._capture.set_paused(window.shortcuts_blocked)
        self._capture.set_capturing(window.capture_waits or window.capture.is_active)

    @Slot(str, object)
    def _insert(self, text: str, source: Source) -> None:
        # The last one may still wait before it gives the clipboard back.
        self._insertion.stop()
        # Otherwise the selection would count as the earlier content of the clipboard.
        self._selection.finish_clipboard()
        self._insertion.start(text, source)
        self._window_changed()

    @Slot()
    def _showing_changed(self) -> None:
        self._capture.set_showing(self._window.screen_translation.is_active)

    @Slot()
    def stop(self) -> None:
        self._insertion.stop()
        self._selection.stop()
        self._capture.stop()
