"""Read a fresh copy from the foreground application after the global shortcut."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import replace
from os import getpid
from time import monotonic

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication

from dlx_tray.ui.clipboard_keeper import ClipboardKeeper

if sys.platform == "win32":
    from dlx_tray.ui import _win32_hotkey as native


class SelectionHotkey(QObject):
    # The text, and the window that it came from.
    selection_ready = Signal(str, object)
    _activated = Signal(object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._hook: native.KeyboardHook | None = None
        self._generation = object()
        self._capture: native.Capture | None = None
        self._first: str | None = None
        # Ctrl+C twice is a copy of the user and stays in the clipboard.
        self._keeps_clipboard = False
        self._keeper = ClipboardKeeper(self._input_serial, self)
        self._deadline = 0.0
        self._paused = False
        self._ignored: frozenset[str] = frozenset()
        self._clipboard_updates = 0
        self._timer = QTimer(self)
        self._timer.setInterval(15)
        self._timer.timeout.connect(self._poll)
        self._activated.connect(self._begin, Qt.ConnectionType.QueuedConnection)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.dataChanged.connect(self._data_changed)

    def configure(self, shortcut: str) -> bool:
        self.stop()
        if sys.platform != "win32" or not shortcut:
            return True
        generation = self._generation
        self._hook = native.KeyboardHook(
            shortcut,
            lambda capture: self._activated.emit(generation, capture),
            lambda: self._clipboard_updates,
        )
        self._hook.set_paused(self._paused)
        self._hook.ignored = self._ignored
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
            self._hook.set_paused(paused)
            if paused:
                # The hook counts the pause as input, but the user copies nothing with it.
                self._keeper.expect_input()
        if paused:
            self._clear()

    @Slot()
    def stop(self) -> None:
        self._generation = object()
        self._clear()
        self._keeper.stop()
        if self._hook is not None:
            self._hook.stop()
            self._hook = None

    def finish_clipboard(self) -> None:
        """Give the clipboard back now, because somebody else is about to use it."""
        self._clear()
        self._keeper.stop()

    def _input_serial(self) -> int:
        return self._hook.input_serial if self._hook is not None else -1

    def _clear(self) -> None:
        if self._keeps_clipboard:
            self._keeps_clipboard = False
            self._keeper.release()
        self._timer.stop()
        self._capture = None
        self._first = None

    @Slot()
    def _data_changed(self) -> None:
        self._clipboard_updates += 1

    @Slot(object, object)
    def _begin(self, generation: object, capture: native.Capture) -> None:
        if generation is not self._generation or self._is_blocked():
            return
        self._clear()
        self._capture = capture
        self._deadline = monotonic() + 1.0
        if capture.copy:
            self._keeps_clipboard = True
            self._keeper.begin(capture.window, capture.input_serial)
            # The app of the earlier content may need time to hand it over.
            self._deadline += 1.0
        self._timer.start()

    @Slot()
    def _poll(self) -> None:
        capture = self._capture
        if self._keeps_clipboard:
            self._keeper.observe()
        if monotonic() >= self._deadline:
            self._clear()
            return
        if capture is None:
            return
        if not self._is_current(capture):
            self._clear()
            return
        if capture.copy:
            if not native.modifiers_down() and self._may_copy():
                self._capture = replace(
                    capture,
                    sequence=native.clipboard_sequence(),
                    clipboard_updates=self._clipboard_updates,
                    copy=False,
                )
                if self._keeps_clipboard:
                    self._keeper.copy_requested()
                if native.copy_selection():
                    self._deadline = monotonic() + 1.0
                else:
                    self._clear()
            return

        sequence = native.clipboard_sequence()
        if not sequence or not native.clipboard_comes_from(capture.window):
            return
        # A clipboard update can arrive before Windows renders the selected text.
        if sequence == capture.sequence and self._clipboard_updates == capture.clipboard_updates:
            return
        text = QGuiApplication.clipboard().text()
        if (
            sequence != capture.sequence
            and native.clipboard_sequence() == sequence
            and native.clipboard_comes_from(capture.window)
            and self._is_current(capture)
            and text.strip()
        ):
            self._accept_sample(capture, text)

    def _is_current(self, capture: native.Capture) -> bool:
        return (
            self._hook is not None
            and self._hook.input_serial == capture.input_serial
            and native.foreground() == capture.window
            and not self._pointer_pressed()
            and not self._is_blocked()
        )

    def _pointer_pressed(self) -> bool:
        # A short click between two looks can copy too.
        return self._keeper.is_touched if self._keeps_clipboard else native.pointer_buttons_down()

    def _may_copy(self) -> bool:
        return not self._keeps_clipboard or self._keeper.is_ready()

    def _is_blocked(self) -> bool:
        return self._paused or QGuiApplication.modalWindow() is not None

    def _accept_sample(self, capture: native.Capture, text: str) -> None:
        if self._first is not None:
            matches = text == self._first
            self._clear()
            if matches:
                source = native.source_of(capture.window)
                # A text of this app has no other program to go back to.
                self.selection_ready.emit(text, source if source.process != getpid() else None)
        else:
            self._first = text
            self._capture = replace(capture, copy=True)
