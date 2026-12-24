"""Translate a selected text in its own thread and describe the progress for a popup."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic
from typing import Literal

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QTextDocument

from dlx_tray.core.models import ProviderUnavailableError, RateLimitedError, TranslationError
from dlx_tray.core.pipeline import FailureAction, JobResult
from dlx_tray.core.retry import whole_seconds
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.term_hint import TermHint
from dlx_tray.ui.translation_controller import document_text
from dlx_tray.ui.workers import TranslationWorker

Tone = Literal["done", "wait", "problem"]


class SelectionController(QObject):
    """One translation of a selected text. Without a worker it only shows why there is none."""

    changed = Signal()
    # A new message, without every second of a countdown.
    announced = Signal(str)
    # Emitted once nothing runs any more. The value says whether to continue in AI mode.
    finished = Signal(bool)

    def __init__(
        self,
        worker: TranslationWorker | None,
        status: str,
        parent: QObject | None = None,
        *,
        cooldown_deadline: Callable[[], float],
        can_open_in_ai: bool,
        target_name: str = "",
    ) -> None:
        super().__init__(parent)
        self.document = QTextDocument(self)
        self.hint = TermHint(self)
        self._worker = worker
        self._thread: QThread | None = None
        self._translates = worker is not None
        self._target_name = target_name
        self._cooldown_deadline = cooldown_deadline
        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setInterval(1000)
        self._cooldown_timer.timeout.connect(self._show_cooldown)
        self._translation_error = False
        self._can_open_in_ai = can_open_in_ai
        self._can_continue = True
        self._close_result: bool | None = None
        self._message = self.tr("Translating with DLX…") if worker else status
        self._tone: Tone = "wait" if worker else "problem"

        if worker is not None:
            thread = QThread(self)
            self._thread = thread
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.chunk_failed.connect(self._chunk_failed)
            worker.dlx_rate_limited.connect(self._show_cooldown)
            worker.finished.connect(self._finished)
            worker.failed.connect(self._failed)
            worker.history_save_failed.connect(self._history_failed)
            worker.finished.connect(thread.quit)
            worker.failed.connect(thread.quit)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(self._stopped)
            thread.start()

    # Values and actions for QML

    @qt_property(bool)
    def translates(self) -> bool:
        return self._translates

    @qt_property(str)
    def target_name(self) -> str:
        """The language of the translation."""
        return self._target_name

    @qt_property(bool, notify=changed)
    def is_running(self) -> bool:
        return self._thread is not None and self._tone == "wait"

    @qt_property(str, notify=changed)
    def message(self) -> str:
        return self._message

    @qt_property(str, notify=changed)
    def tone(self) -> str:
        return self._tone

    @qt_property(bool, notify=changed)
    def can_copy(self) -> bool:
        return not self.document.isEmpty()

    @qt_property(QObject)
    def term_hint(self) -> QObject:
        return self.hint

    @qt_property(bool)
    def offers_ai(self) -> bool:
        return self._can_open_in_ai

    @qt_property(bool, notify=changed)
    def can_open_in_ai(self) -> bool:
        return self._can_open_in_ai and self._can_continue and self._close_result is None

    @Slot()
    def copy(self) -> None:
        QGuiApplication.clipboard().setText(document_text(self.document))

    @Slot()
    def open_in_ai(self) -> None:
        if self.can_open_in_ai:
            self._close(True)

    @Slot()
    def close(self) -> None:
        self._close(False)

    # State

    @Slot(bool)
    def set_can_continue(self, allowed: bool) -> None:
        """Allow the AI mode while the main window can take the text."""
        self._can_continue = allowed
        self.changed.emit()

    def _show(self, message: str, tone: Tone, *, announce: bool = True) -> None:
        repeated = message == self._message
        self._message = message
        self._tone = tone
        self.changed.emit()
        if announce and not repeated:
            self.announced.emit(message)

    @Slot(object)
    def _chunk_failed(self, error: TranslationError) -> None:
        if self._worker is not None:
            self._worker.answer_failure(FailureAction.CANCEL)
        if self._close_result is not None:
            return
        self._translation_error = True
        if isinstance(error, RateLimitedError):
            self._show_cooldown()
            return
        self._cooldown_timer.stop()
        if isinstance(error, ProviderUnavailableError):
            message = self.tr("DLX is unavailable. Check the connection and try again.")
        else:
            message = self.tr("DLX translation failed. Check Settings and try again.")
        self._show(message, "problem")

    @Slot()
    def _show_cooldown(self) -> None:
        if self._close_result is not None:
            return
        seconds = whole_seconds(self._cooldown_deadline() - monotonic())
        if seconds > 0:
            starts = not self._cooldown_timer.isActive()
            if starts:
                self._cooldown_timer.start()
            message = self.tr("DLX is rate-limited. Try again in {seconds} s.")
            self._show(message.format(seconds=seconds), "problem", announce=starts)
        else:
            self._cooldown_timer.stop()
            if self._translation_error:
                self._show(self.tr("DLX was rate-limited. Try again."), "problem")
            else:
                self._show(self.tr("Translating with DLX…"), "wait")

    @Slot(object)
    def _finished(self, result: JobResult) -> None:
        if self._close_result is not None:
            return
        self.document.setPlainText(result.text)
        self.hint.show(result.missing_terms)
        self.changed.emit()
        if not result.cancelled and not self._translation_error:
            self._cooldown_timer.stop()
            self._show(self.tr("Translation complete."), "done")

    @Slot()
    def _failed(self) -> None:
        if self._close_result is None and not self._translation_error:
            self._cooldown_timer.stop()
            message = self.tr(
                "Translation failed unexpectedly. Report it from About → Copy diagnostics."
            )
            self._show(message, "problem")

    @Slot()
    def _history_failed(self) -> None:
        if self._close_result is None:
            message = self.tr("Translation complete. Could not save to history.")
            self._show(message, "problem")

    # Closing

    def _close(self, open_in_ai: bool) -> None:
        if self._close_result is not None:
            return
        self._close_result = open_in_ai
        self._cooldown_timer.stop()
        if self._thread is None:
            self.finished.emit(open_in_ai)
            return
        if self._worker is not None:
            self._worker.cancel()
        self._show(self.tr("Cancelling…"), "wait")

    @Slot()
    def _stopped(self) -> None:
        assert self._thread is not None
        self._thread.wait()
        self._thread.deleteLater()
        self._thread = self._worker = None
        if self._close_result is not None:
            self.finished.emit(self._close_result)

    def stop_workers(self) -> None:
        if self._thread is not None:
            if self._worker is not None:
                self._worker.cancel()
            self._thread.quit()
            self._thread.wait()
