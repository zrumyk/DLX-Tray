"""Give the clipboard its earlier content back after a shortcut has copied a selection."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from threading import Thread
from time import monotonic, sleep

from PySide6.QtCore import QObject, QTimer, Slot

if sys.platform == "win32":
    from dlx_tray.ui import _win32_clipboard as clipboard
    from dlx_tray.ui import _win32_hotkey as native

log = logging.getLogger(__name__)

# An app can write a copy in several steps.
_QUIET_SECONDS = 0.1
# How long after its request a copy can still come, before and after the first one came.
_FIRST_COPY_SECONDS = 5.0
_NEXT_COPY_SECONDS = 1.0
_BUSY_SECONDS = 2.0
_STOP_ATTEMPTS = 10


class _Reading:
    """Reads the clipboard in a thread that may hang with the app that owns the content."""

    def __init__(self) -> None:
        self.is_done = False
        self.content: clipboard.ClipboardContent | None = None
        Thread(target=self._run, name="DLX clipboard", daemon=True).start()

    def _run(self) -> None:
        try:
            self.content = clipboard.read_clipboard()
        finally:
            self.is_done = True


class ClipboardKeeper(QObject):
    """Holds the content from before the first copy until the last copy has come.

    Only a change that surely comes from a requested copy is undone: the app of the selection owns
    the clipboard and no key and no mouse button was pressed since. Everything else stays.
    """

    def __init__(self, input_serial: Callable[[], int], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._input_serial = input_serial
        self._serial = 0
        self._window = 0
        self._touched = False
        self._reading: _Reading | None = None
        self._content: clipboard.ClipboardContent | None = None
        # The number of the clipboard after the last change that is known to be a requested copy.
        self._sequence = 0
        self._has_copy = False
        self._is_pending = False
        self._asked_at = self._changed_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(15)
        self._timer.timeout.connect(self._step)

    def begin(self, window: int, input_serial: int) -> None:
        """Keep what is in the clipboard now, or what an unfinished capture has kept."""
        self._timer.stop()
        # The shortcut itself is one key.
        self._serial += 1
        self.observe()
        if self._content is None or window != self._window or self.is_touched:
            self.stop()
            self._touched = False
            self._window = window
            self._serial = input_serial
            native.pointer_used()
            self._reading = _Reading()

    def is_ready(self) -> bool:
        """Whether a copy may be requested now without losing anything."""
        if self._reading is not None:
            if not self._reading.is_done:
                return False
            self._content, self._reading = self._reading.content, None
            if self._content is not None:
                self._sequence = self._content.sequence
        else:
            self.observe()
        if self._content is not None and native.clipboard_sequence() == self._sequence:
            return True
        # Something new came before the first copy, so this is what has to be kept.
        self._forget()
        self._reading = _Reading()
        return False

    def copy_requested(self) -> None:
        self._is_pending = True
        self._asked_at = monotonic()

    @property
    def is_touched(self) -> bool:
        """Whether the user pressed a key or a mouse button since the shortcut."""
        if native.pointer_used() or self._input_serial() != self._serial:
            self._touched = True
        return self._touched

    def observe(self) -> None:
        """Follow the changes of the clipboard and let go if one is not from a requested copy."""
        # Always ask, because Windows reports a short click only once.
        touched = self.is_touched
        if self._content is None or not (self._is_pending or self._has_copy):
            return
        sequence = native.clipboard_sequence()
        if sequence == self._sequence:
            return
        if touched or not native.clipboard_comes_from(self._window):
            self._forget()
            return
        self._sequence = sequence
        self._has_copy = True
        self._is_pending = False
        self._changed_at = monotonic()

    def release(self) -> None:
        """The capture has ended, so the earlier content can come back."""
        self._reading = None
        if self._content is not None:
            self._timer.start()

    @Slot()
    def stop(self) -> None:
        """Give the content back at once, for example because the app ends."""
        self.observe()
        for _attempt in range(_STOP_ATTEMPTS):
            if self._content is None or not self._has_copy:
                break
            if self._give_back() is not clipboard.GiveBack.BUSY:
                break
            sleep(0.01)
        self._forget()

    def _forget(self) -> None:
        self._timer.stop()
        self._reading = self._content = None
        self._has_copy = self._is_pending = False

    @Slot()
    def _step(self) -> None:
        self.observe()
        if self._content is None:
            return
        now = monotonic()
        if self._is_pending:
            wait = _NEXT_COPY_SECONDS if self._has_copy else _FIRST_COPY_SECONDS
            if now < self._asked_at + wait:
                return
            self._is_pending = False
            self._changed_at = now
        if not self._has_copy:
            self._forget()
        elif now >= self._changed_at + _QUIET_SECONDS:
            result = self._give_back()
            if result is clipboard.GiveBack.BUSY and now < self._changed_at + _BUSY_SECONDS:
                return
            # A new number is looked at in the next step.
            if result is not clipboard.GiveBack.CHANGED:
                self._forget()

    def _give_back(self) -> clipboard.GiveBack:
        assert self._content is not None
        if self._content.is_unreadable:
            result = clipboard.GiveBack.FAILED
        else:
            result = clipboard.give_back(self._content, self._sequence)
        if result is clipboard.GiveBack.FAILED:
            log.warning("Could not give the clipboard its earlier content back")
        return result
