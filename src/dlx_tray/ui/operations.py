"""Run one background worker at a time and track its progress."""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal, Slot

from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.workers import FileIOWorker, TermExtractionWorker, TranslationWorker

type Worker = TranslationWorker | FileIOWorker | TermExtractionWorker


class Operations(QObject):
    busy_changed = Signal(bool)
    progress_changed = Signal()
    cancelled = Signal()
    stopped = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: Worker | None = None
        self._text = ""
        self._value = 0
        self._maximum = 0
        self._cancellable = False
        self._can_cancel = False

    @qt_property(str, notify=progress_changed)
    def text(self) -> str:
        return self._text

    @qt_property(int, notify=progress_changed)
    def value(self) -> int:
        return self._value

    @qt_property(int, notify=progress_changed)
    def maximum(self) -> int:
        return self._maximum

    @qt_property(bool, notify=progress_changed)
    def cancellable(self) -> bool:
        return self._cancellable

    @qt_property(bool, notify=progress_changed)
    def can_cancel(self) -> bool:
        return self._can_cancel

    @qt_property(bool, notify=busy_changed)
    def is_busy(self) -> bool:
        return self._thread is not None

    @property
    def worker(self) -> Worker | None:
        return self._worker

    def start(self, worker: Worker, text: str, *, maximum: int = 0, cancellable: bool) -> None:
        assert self._thread is None
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        self._text = text
        self._value = 0
        self._maximum = maximum
        self._cancellable = self._can_cancel = cancellable
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._worker_stopped)
        self.progress_changed.emit()
        self.busy_changed.emit(True)
        thread.start()

    def report(self, value: int, maximum: int, text: str) -> None:
        self._value = value
        self._maximum = maximum
        if self.can_cancel:
            self._text = text
        self.progress_changed.emit()

    def finalize(self, text: str) -> None:
        """Show the last step, which can no longer be cancelled."""
        self._can_cancel = False
        self._text = text
        self.progress_changed.emit()

    @Slot()
    def cancel(self) -> None:
        worker = self._worker
        if worker is None or isinstance(worker, FileIOWorker) or not worker.cancel():
            return
        self.finalize(self.tr("Cancelling…"))
        self.cancelled.emit()

    @Slot()
    def _worker_stopped(self) -> None:
        thread, worker = self._thread, self._worker
        assert thread is not None
        thread.wait()
        thread.deleteLater()
        self._thread = None
        self._worker = None
        self.progress_changed.emit()
        self.busy_changed.emit(False)
        self.stopped.emit(worker)

    def shut_down(self) -> None:
        """Join an active worker after the event loop exits."""
        if self._thread is not None:
            self.cancel()
            self._thread.quit()
            self._thread.wait()
