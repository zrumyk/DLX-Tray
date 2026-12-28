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
# How long after its request a copy can still come.
_COPY_SECONDS = 5.0
_BUSY_SECONDS = 2.0
_STOP_SECONDS = 0.5


class _Reading:
    """Reads the clipboard in a thread that may hang with the app that owns the content."""

    def __init__(self) -> None:
        self.is_done = False
        self.is_cancelled = False
        self.content: clipboard.ClipboardContent | None = None
        Thread(target=self._run, name="DLX clipboard", daemon=True).start()

    def _run(self) -> None:
        try:
            self.content = clipboard.read_clipboard(lambda: self.is_cancelled)
        finally:
            self.is_done = True


class _Return:
    """Gives the content back in a thread that may hang with the app of the selection."""

    def __init__(self, content: clipboard.ClipboardContent, sequence: int) -> None:
        self._content = content
        self._sequence = sequence
        self.result = clipboard.GiveBack.FAILED, sequence
        self.thread = Thread(target=self._run, name="DLX clipboard", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        self.result = clipboard.give_back(self._content, self._sequence)


class ClipboardKeeper(QObject):
    """Holds the content from before the first copy until the last requested copy has come.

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
        self._return: _Return | None = None
        self._content: clipboard.ClipboardContent | None = None
        # The number of the clipboard after the last change that is known to be a requested copy
        # or the content that was given back.
        self._sequence = 0
        # A copy is in the clipboard instead of the content.
        self._has_copy = False
        # Copies that were requested and have not come yet.
        self._awaited = 0
        self._asked_at = self._changed_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(15)
        self._timer.timeout.connect(self._step)

    def begin(self, window: int, input_serial: int) -> None:
        """Keep what is in the clipboard now, or what an unfinished capture has kept."""
        self._timer.stop()
        # The shortcut itself is one key.
        self.expect_input()
        self._end_return()
        self.observe()
        if self._content is None or window != self._window or self.is_touched:
            self.stop()
            self._touched = False
            self._window = window
            self._serial = input_serial
            native.pointer_used()
            self._reading = _Reading()

    def expect_input(self) -> None:
        """The hook counts one more input that is not from the user."""
        self._serial += 1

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
            if self._content.missing and not (self._awaited or self._has_copy):
                log.warning("Could not keep %s formats of the clipboard", self._content.missing)
            return True
        # Something new came before the first copy, so this is what has to be kept.
        self._forget()
        self._reading = _Reading()
        return False

    def copy_requested(self) -> None:
        self._awaited += 1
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
        if self._content is None or not (self._awaited or self._has_copy):
            return
        sequence = native.clipboard_sequence()
        if sequence == self._sequence:
            return
        if touched or not native.clipboard_comes_from(self._window):
            self._forget()
            return
        self._sequence = sequence
        self._has_copy = True
        self._awaited = max(self._awaited - 1, 0)
        self._changed_at = monotonic()

    def release(self) -> None:
        """The capture has ended, so the earlier content can come back."""
        if self._reading is not None:
            self._reading.is_cancelled = True
            self._reading = None
        if self._content is not None:
            self._timer.start()

    @Slot()
    def stop(self) -> None:
        """Give the content back at once, for example because the app ends."""
        limit = monotonic() + _STOP_SECONDS
        self._end_return()
        self.observe()
        while self._content is not None and self._has_copy and monotonic() < limit:
            self._begin_return()
            self._end_return()
            if self._has_copy:
                # Another program was faster or has the clipboard open.
                sleep(0.01)
                self.observe()
        if self._has_copy:
            log.warning("Could not give the clipboard its earlier content back")
        self._forget()

    def _forget(self) -> None:
        self._timer.stop()
        if self._reading is not None:
            self._reading.is_cancelled = True
        self._reading = self._content = self._return = None
        self._has_copy = False
        self._awaited = 0

    @Slot()
    def _step(self) -> None:
        if self._return is not None:
            if self._return.thread.is_alive():
                return
            self._end_return()
        self.observe()
        if self._content is None:
            return
        now = monotonic()
        if self._has_copy:
            if now >= self._changed_at + _QUIET_SECONDS:
                self._begin_return()
        elif not self._awaited or self._touched or now >= self._asked_at + _COPY_SECONDS:
            # What comes now would not be surely a requested copy.
            self._forget()

    def _begin_return(self) -> None:
        assert self._content is not None
        if self._content.is_unreadable:
            log.warning("Could not keep the earlier content of the clipboard")
            self._forget()
        else:
            self._return = _Return(self._content, self._sequence)

    def _end_return(self) -> None:
        """Take the result, and wait a moment for it if it is not there yet."""
        if self._return is None:
            return
        self._return.thread.join(_STOP_SECONDS)
        if self._return.thread.is_alive():
            # It still ends by itself, but nobody can say when.
            self._forget()
            return
        (result, sequence), self._return = self._return.result, None
        if result is clipboard.GiveBack.DONE:
            self._sequence = sequence
            self._has_copy = False
        elif result is clipboard.GiveBack.FAILED or (
            result is clipboard.GiveBack.BUSY and monotonic() >= self._changed_at + _BUSY_SECONDS
        ):
            log.warning("Could not give the clipboard its earlier content back")
            self._forget()
        # Otherwise the next look at the number decides.
