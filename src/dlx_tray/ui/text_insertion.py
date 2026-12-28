"""Put a translation in the place of the selected text, in the window that it came from."""

from __future__ import annotations

import logging
import sys
from enum import Enum, auto
from threading import Thread, current_thread
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, Signal, Slot

from dlx_tray.ui import app_clipboard

if sys.platform == "win32":
    from dlx_tray.ui import _win32_clipboard as clipboard
    from dlx_tray.ui import _win32_hotkey as native
    from dlx_tray.ui._win32_offer import Offer, clipboard_is_open

if TYPE_CHECKING:
    from dlx_tray.ui._win32_hotkey import Source

log = logging.getLogger(__name__)

# The clipboard can take seconds if its app is slow. After that nobody expects a change of windows.
_START_SECONDS = 3.0
_FRONT_SECONDS = 1.5
# The app needs a moment to give the focus back to its text, and programs that look at every new
# content are refused before the keys are sent.
_SETTLE_SECONDS = 0.1
_TAKE_SECONDS = 3.0
# An app can read the text more than once. A browser does not even show when it reads.
_QUIET_SECONDS = 0.5
_HIDDEN_QUIET_SECONDS = 1.5
_MOST_QUIET_SECONDS = 5.0
_BUSY_SECONDS = 2.0
_STOP_SECONDS = 4.0


class Insertion(Enum):
    TAKEN = auto()
    # The popup has closed, or this app needs the clipboard for something else.
    CANCELLED = auto()
    # In all of these the translation is in the clipboard.
    CLOSED = auto()
    PROTECTED = auto()
    NOT_IN_FRONT = auto()
    NOT_TAKEN = auto()
    # Another program keeps the clipboard, so the translation is not in it.
    NOT_COPIED = auto()


class TextInsertion(QObject):
    """One insertion at a time, in a thread, because other apps can answer slowly."""

    # Whether the app has taken the translation, or why not.
    ended = Signal(object)
    # The clipboard is left alone from now on.
    finished = Signal()
    _done = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: Thread | None = None
        self._is_cancelled = False
        self._done.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    @property
    def is_running(self) -> bool:
        return self._thread is not None

    def start(self, text: str, source: Source) -> None:
        if self._thread is not None:
            return
        self._is_cancelled = False
        app_clipboard.finish_first(self.stop)
        self._thread = Thread(
            target=self._run, args=(text, source), name="DLX insertion", daemon=True
        )
        self._thread.start()

    @Slot()
    def cancel(self) -> None:
        """Send no keys any more and leave the translation in the clipboard."""
        self._is_cancelled = True

    @Slot()
    def stop(self) -> None:
        """End now, because the app itself needs the clipboard or ends."""
        thread = self._thread
        if thread is None:
            return
        self._is_cancelled = True
        thread.join(_STOP_SECONDS)
        if thread.is_alive():
            log.warning("Could not finish the insertion")
        else:
            self._finish(thread)

    @Slot(object)
    def _finish(self, thread: Thread) -> None:
        # stop() may have been faster than the signal.
        if thread is self._thread:
            self._thread = None
            app_clipboard.finished(self.stop)
            self.finished.emit()

    def _run(self, text: str, source: Source) -> None:
        offer = None
        try:
            offer = Offer(text)
            problem, earlier = self._insert(offer, source)
            log.info("Insertion: %s", problem.name)
            self.ended.emit(problem)
            if problem is Insertion.TAKEN:
                self._give_back(offer, earlier)
        except Exception as error:
            log.error("The insertion failed: %s", type(error).__name__)
            self.ended.emit(Insertion.NOT_COPIED)
        finally:
            if offer is not None:
                offer.close()
            self._done.emit(current_thread())

    def _insert(
        self, offer: Offer, source: Source
    ) -> tuple[Insertion, clipboard.ClipboardContent | None]:
        started = monotonic()
        result = self._obstacle(source)
        earlier = None
        if result is None:
            earlier = self._offer_instead(offer)
            if not offer.sequence:
                # Nothing was replaced, so the earlier content is still there.
                return (Insertion.CANCELLED if self._is_cancelled else Insertion.NOT_COPIED), None
            result = self._paste(offer, source, started + _START_SECONDS)
        if result is not Insertion.TAKEN and not offer.leave_text():
            if earlier is not None and offer.sequence:
                self._return(offer, earlier)
            result = Insertion.NOT_COPIED
        if self._is_cancelled and result is not Insertion.TAKEN:
            result = Insertion.CANCELLED
        return result, earlier

    def _obstacle(self, source: Source) -> Insertion | None:
        if not source.is_open:
            return Insertion.CLOSED
        if not native.takes_keys(source.process):
            # The program can have ended meanwhile.
            return Insertion.PROTECTED if source.is_open else Insertion.CLOSED
        return None

    def _offer_instead(self, offer: Offer) -> clipboard.ClipboardContent | None:
        """Keep the content of the clipboard and put the promise of the translation in."""
        limit = monotonic() + _BUSY_SECONDS
        while not self._is_cancelled:
            earlier = clipboard.read_clipboard(lambda: self._is_cancelled)
            is_late = monotonic() >= limit
            if earlier is None and not is_late:
                offer.wait(0.02)
                continue
            sequence = earlier.sequence if earlier is not None else native.clipboard_sequence()
            result = offer.put(sequence)
            if result is clipboard.GiveBack.DONE:
                return earlier
            if result is clipboard.GiveBack.FAILED or is_late:
                break
            offer.wait(0.02)
        return None

    def _paste(self, offer: Offer, source: Source, start_limit: float) -> Insertion:
        # A key that is still down would repeat in the other window and replace the selection.
        while not native.keys_released():
            if self._gives_up(start_limit):
                return Insertion.NOT_IN_FRONT
            offer.wait(0.01)
        if self._gives_up(start_limit):
            return Insertion.NOT_IN_FRONT
        native.bring_to_front(source.window)
        limit = monotonic() + _FRONT_SECONDS
        since: float | None = None
        while since is None or monotonic() < since + _SETTLE_SECONDS:
            if self._gives_up(limit):
                return Insertion.NOT_IN_FRONT
            offer.wait(0.01)
            if native.foreground() != source.window or not native.keys_released():
                since = None
            elif since is None:
                since = monotonic()
        if offer.is_lost:
            return Insertion.NOT_TAKEN
        offer.find_takers = lambda: native.processes_in(source.window)
        # The last look, directly before the keys.
        if not source.is_open or native.foreground() != source.window:
            return Insertion.NOT_IN_FRONT
        if not native.paste():
            return Insertion.NOT_TAKEN
        limit = monotonic() + _TAKE_SECONDS
        while offer.taken_at is None:
            if self._gives_up(limit) or offer.is_lost:
                return Insertion.NOT_TAKEN
            offer.wait(0.01)
        return Insertion.TAKEN

    def _gives_up(self, limit: float) -> bool:
        return self._is_cancelled or monotonic() >= limit

    def _give_back(self, offer: Offer, earlier: clipboard.ClipboardContent | None) -> None:
        """Give the earlier content back after a while in which nobody was seen reading."""
        if earlier is None or earlier.is_unreadable:
            log.warning("Could not keep the earlier content of the clipboard")
            return
        quiet = _HIDDEN_QUIET_SECONDS if offer.has_hidden_reader else _QUIET_SECONDS
        quiet_since = monotonic()
        limit = quiet_since + _MOST_QUIET_SECONDS
        while monotonic() < quiet_since + quiet:
            if self._gives_up(limit):
                # The app may still read, so the translation stays.
                return
            offer.wait(0.005)
            if clipboard_is_open():
                quiet_since = monotonic()
        self._return(offer, earlier)

    def _return(self, offer: Offer, earlier: clipboard.ClipboardContent) -> None:
        limit = monotonic() + _BUSY_SECONDS
        while True:
            result, _number = clipboard.give_back(earlier, offer.sequence)
            if result is not clipboard.GiveBack.BUSY or self._gives_up(limit):
                break
            offer.wait(0.02)
        if result in (clipboard.GiveBack.BUSY, clipboard.GiveBack.FAILED):
            log.warning("Could not give the clipboard its earlier content back")
