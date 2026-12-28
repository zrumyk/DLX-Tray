"""Put a translation in the place of the selected text, in the window that it came from."""

from __future__ import annotations

import logging
import sys
from enum import Enum, auto
from threading import Thread
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, Signal, Slot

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
# An app can read the text more than once.
_QUIET_SECONDS = 0.5
_BUSY_SECONDS = 2.0
_STOP_SECONDS = 4.0


class Insertion(Enum):
    TAKEN = auto()
    # In all of these the translation is in the clipboard.
    CLOSED = auto()
    PROTECTED = auto()
    NOT_IN_FRONT = auto()
    NOT_TAKEN = auto()
    # Another program keeps the clipboard, so the translation is nowhere.
    NOT_COPIED = auto()


class TextInsertion(QObject):
    """One insertion at a time, in a thread, because other apps can answer slowly."""

    # Whether the app has taken the translation, or why not.
    ended = Signal(object)
    # The clipboard is left alone from now on.
    finished = Signal()
    _done = Signal()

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
        self._thread = Thread(
            target=self._run, args=(text, source), name="DLX insertion", daemon=True
        )
        self._thread.start()

    @Slot()
    def stop(self) -> None:
        """Leave the clipboard in a good state, because the app ends."""
        if self._thread is None:
            return
        self._is_cancelled = True
        self._thread.join(_STOP_SECONDS)
        if self._thread.is_alive():
            log.warning("Could not finish the insertion")

    @Slot()
    def _finish(self) -> None:
        self._thread = None
        self.finished.emit()

    def _run(self, text: str, source: Source) -> None:
        offer = Offer(text)
        try:
            self._insert(offer, source)
        finally:
            offer.close()
            self._done.emit()

    def _insert(self, offer: Offer, source: Source) -> None:
        started = monotonic()
        problem = self._obstacle(source)
        earlier = None
        if problem is None:
            earlier = self._offer_instead(offer)
            if offer.sequence:
                problem = self._paste(offer, source, started + _START_SECONDS)
            else:
                problem = Insertion.NOT_COPIED
        if problem is not None:
            if not offer.leave_text():
                problem = Insertion.NOT_COPIED
            log.info("The translation was not inserted: %s", problem.name)
            self.ended.emit(problem)
            return
        log.info("The translation was taken")
        self.ended.emit(Insertion.TAKEN)
        if earlier is None or earlier.is_unreadable:
            log.warning("Could not keep the earlier content of the clipboard")
        else:
            self._give_back(offer, earlier)

    def _obstacle(self, source: Source) -> Insertion | None:
        if not source.is_open:
            return Insertion.CLOSED
        if not native.takes_keys(source.process):
            return Insertion.PROTECTED
        return None

    def _offer_instead(self, offer: Offer) -> clipboard.ClipboardContent | None:
        """Keep the content of the clipboard and put the promise of the translation in."""
        limit = monotonic() + _BUSY_SECONDS
        while not self._is_cancelled:
            earlier = clipboard.read_clipboard(lambda: self._is_cancelled)
            sequence = earlier.sequence if earlier is not None else native.clipboard_sequence()
            result = offer.put(sequence)
            if result is clipboard.GiveBack.DONE:
                return earlier
            if result is clipboard.GiveBack.FAILED or monotonic() >= limit:
                break
            offer.wait(0.02)
        return None

    def _paste(self, offer: Offer, source: Source, start_limit: float) -> Insertion | None:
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
        return None

    def _gives_up(self, limit: float) -> bool:
        return self._is_cancelled or monotonic() >= limit

    def _give_back(self, offer: Offer, earlier: clipboard.ClipboardContent) -> None:
        """Give the earlier content back once the app has surely finished reading."""
        quiet_since = monotonic()
        while monotonic() < quiet_since + _QUIET_SECONDS:
            offer.wait(0.005)
            if clipboard_is_open():
                quiet_since = monotonic()
        limit = monotonic() + _BUSY_SECONDS
        while True:
            result, _number = clipboard.give_back(earlier, offer.sequence)
            if result is not clipboard.GiveBack.BUSY or monotonic() >= limit:
                break
            offer.wait(0.02)
        if result in (clipboard.GiveBack.BUSY, clipboard.GiveBack.FAILED):
            log.warning("Could not give the clipboard its earlier content back")
