"""Combine connection, provider and action messages into one status line."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController


class StatusController(QObject):
    changed = Signal()
    dlx_start_requested = Signal()

    def __init__(self, translation: TranslationController, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._translation = translation
        self._message = ""
        self._pause = ""
        self._queue = ""
        self._queue_waits = False
        self._outcome = ""
        # What the keys for AI have done today, on a page with AI.
        self._today = ""
        self._offers_dlx_start = False
        translation.status_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        translation.message_changed.connect(self._show_outcome)

    @Slot(str)
    def show_message(self, message: str) -> None:
        self._message = message
        self.changed.emit()

    @Slot(str)
    def _show_outcome(self, message: str) -> None:
        self._outcome = message
        self.show_message(message)

    @Slot()
    def drop_outcome(self) -> None:
        """Forget the outcome of an earlier translation, but no other message."""
        if self._message and self._message == self._outcome:
            self.show_message("")

    @Slot(str)
    def show_pause(self, pause: str) -> None:
        """Show a cooldown that no running translation reports."""
        if pause != self._pause:
            self._pause = pause
            self.changed.emit()

    def show_today(self, text: str) -> None:
        if text != self._today:
            self._today = text
            self.changed.emit()

    def offer_dlx_start(self, offered: bool) -> None:
        if offered != self._offers_dlx_start:
            self._offers_dlx_start = offered
            self.changed.emit()

    @Slot()
    def start_dlx(self) -> None:
        self.dlx_start_requested.emit()

    @qt_property(bool, notify=changed)
    def dlx_start_offered(self) -> bool:
        """Whether DLX has given up starting by itself."""
        return self._offers_dlx_start

    def show_queue(self, text: str, *, waits: bool) -> None:
        """Show which file of several ones is translated, or how long the queue waits."""
        if (text, waits) != (self._queue, self._queue_waits):
            self._queue, self._queue_waits = text, waits
            self.changed.emit()

    @qt_property(str, notify=changed)
    def message(self) -> str:
        """The outcome of the last action."""
        return self._message

    @qt_property(str, notify=changed)
    def text(self) -> str:
        translation = self._translation
        return (
            (self._queue if self._queue_waits or not translation.waits_to_retry else "")
            or translation.retry_text
            or self._pause
            or self._message
            or translation.shown_status
        )

    @qt_property(str, notify=changed)
    def details(self) -> str:
        """What `text` leaves out: the outcome, the connection and the provider that answered."""
        translation = self._translation
        status = translation.shown_status
        outcome = self._message if self._queue or translation.retry_text or self._pause else ""
        connection = status if status != self.text else ""
        if self._today:
            # The sheet itself says that AI has translated.
            return " · ".join(filter(None, (outcome, self._today)))
        parts = outcome, connection, translation.provider_text
        return " · ".join(filter(None, parts))

    @qt_property(str, notify=changed)
    def tone(self) -> str:
        translation = self._translation
        if self._queue or translation.retry_text or self._pause:
            return "wait"
        if self._message:
            return "message"
        return "ready" if translation.unavailable_reason is None else "wait"

    @qt_property(bool, notify=changed)
    def key_offered(self) -> bool:
        return self._translation.key_offered
