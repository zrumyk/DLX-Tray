"""Run one background worker at a time and track its progress."""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal, Slot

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
        self.text = ""
        self.value = 0
        self.maximum = 0
        self.cancellable = False
        self.can_cancel = False

    @property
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
        self.text = text
        self.value = 0
        self.maximum = maximum
        self.cancellable = self.can_cancel = cancellable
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
        self.value = value
        self.maximum = maximum
        if self.can_cancel:
            self.text = text
        self.progress_changed.emit()

    def finalize(self, text: str) -> None:
        """Show the last step, which can no longer be cancelled."""
        self.can_cancel = False
        self.text = text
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
