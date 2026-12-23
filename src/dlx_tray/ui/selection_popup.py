"""Translate captured text in a dialog without replacing the main window's input."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic

from PySide6.QtCore import Qt, QThread, QTimer, Slot
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from dlx_tray.core.models import ProviderUnavailableError, RateLimitedError, TranslationError
from dlx_tray.core.pipeline import FailureAction, JobResult
from dlx_tray.core.retry import whole_seconds
from dlx_tray.ui.workers import TranslationWorker


class SelectionPopup(QDialog):
    def __init__(
        self,
        worker: TranslationWorker | None,
        status: str,
        parent: QWidget | None,
        *,
        cooldown_deadline: Callable[[], float],
        can_open_in_ai: bool,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Selection translation"))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.resize(480, 260)
        self._worker = worker
        self._thread: QThread | None = None
        self._cooldown_deadline = cooldown_deadline
        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setInterval(1000)
        self._cooldown_timer.timeout.connect(self._show_cooldown)
        self._translation_error = False
        self._close_result: int | None = None
        self._status = QLabel(self.tr("Translating with DLX…") if worker else status)
        self._status.setWordWrap(True)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName(self.tr("Translation"))
        self.preview.setVisible(worker is not None)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.copy_button = buttons.addButton(
            self.tr("&Copy"), QDialogButtonBox.ButtonRole.ActionRole
        )
        self.copy_button.setEnabled(False)
        self.copy_button.setVisible(worker is not None)
        self.copy_button.clicked.connect(self._copy)
        self.open_in_ai_button = buttons.addButton(
            self.tr("Open in AI"), QDialogButtonBox.ButtonRole.ActionRole
        )
        self.open_in_ai_button.setVisible(can_open_in_ai)
        self.open_in_ai_button.clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self._status)
        layout.addWidget(self.preview)
        layout.addWidget(buttons)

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

    @Slot(bool)
    def set_main_window_busy(self, busy: bool) -> None:
        self.open_in_ai_button.setEnabled(not busy and self._close_result is None)

    @Slot(object)
    def _chunk_failed(self, error: TranslationError) -> None:
        if self._worker is not None:
            self._worker.answer_failure(FailureAction.CANCEL)
        if self._close_result is not None:
            return
        self._translation_error = True
        if isinstance(error, RateLimitedError):
            self._show_cooldown()
        else:
            self._cooldown_timer.stop()
            if isinstance(error, ProviderUnavailableError):
                self._status.setText(
                    self.tr("DLX is unavailable. Check the connection and try again.")
                )
            else:
                self._show_failure()

    @Slot()
    def _show_cooldown(self) -> None:
        if self._close_result is not None:
            return
        seconds = whole_seconds(self._cooldown_deadline() - monotonic())
        if seconds > 0:
            if not self._cooldown_timer.isActive():
                self._cooldown_timer.start()
            self._status.setText(
                self.tr("DLX is rate-limited. Try again in {seconds} s.").format(seconds=seconds)
            )
        else:
            self._cooldown_timer.stop()
            self._status.setText(
                self.tr("DLX was rate-limited. Try again.")
                if self._translation_error
                else self.tr("Translating with DLX…")
            )

    @Slot(object)
    def _finished(self, result: JobResult) -> None:
        if self._close_result is not None:
            return
        self.preview.setPlainText(result.text)
        self.copy_button.setEnabled(bool(result.text))
        if not result.cancelled and not self._translation_error:
            self._cooldown_timer.stop()
            self._status.setText(self.tr("Translation complete."))

    def _show_failure(self) -> None:
        self._status.setText(self.tr("DLX translation failed. Check Settings and try again."))

    @Slot()
    def _failed(self) -> None:
        if self._close_result is None and not self._translation_error:
            self._cooldown_timer.stop()
            self._status.setText(
                self.tr(
                    "Translation failed unexpectedly. "
                    "Report it from Help → About DLX Tray → Copy diagnostics."
                )
            )

    @Slot()
    def _history_failed(self) -> None:
        self._status.setText(self.tr("Translation complete. Could not save to history."))

    @Slot()
    def _copy(self) -> None:
        QApplication.clipboard().setText(self.preview.toPlainText())

    def done(self, result: int) -> None:
        self._close_result = result
        if self._worker is not None:
            self._worker.cancel()
        self._cooldown_timer.stop()
        if self._thread is not None:
            self.open_in_ai_button.setEnabled(False)
            self._status.setText(self.tr("Cancelling…"))
        self._finish_close()

    @Slot()
    def _stopped(self) -> None:
        assert self._thread is not None
        self._thread.wait()
        self._thread.deleteLater()
        self._thread = self._worker = None
        self._finish_close()

    def _finish_close(self) -> None:
        result = self._close_result
        if result is not None and self._thread is None:
            super().done(result)

    def stop_workers(self) -> None:
        if self._worker is not None and self._thread is not None:
            self._worker.cancel()
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
