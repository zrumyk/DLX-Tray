"""Bridge a synchronous translation job to queued Qt signals."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, Lock, get_ident
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QThread, Signal

from dlx_tray.contracts.ai_models import EXTRACT_TERMS_MAX_UNITS
from dlx_tray.contracts.hyperlinks import (
    hyperlink_ids,
    plain_hyperlink_text,
    strip_residual_hyperlinks,
)
from dlx_tray.core import chunker
from dlx_tray.core.models import (
    Chunk,
    Formality,
    Language,
    TermGlossary,
    TranslationCancelledError,
    TranslationError,
)
from dlx_tray.core.pipeline import (
    FailureAction,
    JobResult,
    ProgressCallback,
    TranslationJob,
)
from dlx_tray.core.profiles import ThinkingLevel
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.base import AiTranslator, BlockTranslator
from dlx_tray.providers.deeplx import PROVIDER_NAME as DLX_NAME
from dlx_tray.services.history import HistoryStore
from dlx_tray.services.ocr import OcrCancelledError
from dlx_tray.services.term_extraction import extraction_request

if TYPE_CHECKING:
    from dlx_tray.ui.document_pictures import PictureReading, TranslatedPictures

from dlx_tray.ui.ai_cost import JobCost

log = logging.getLogger(__name__)


class WorkerThread(QThread):
    """Runs a worker, which itself stays an object of the interface.

    Never move a worker into its thread and delete it there. Qt holds a lock while it deletes an
    object that listens to a signal, and PySide then waits for Python. The interface can hold
    Python and wait for the same lock, and the app hangs. PySide 6.12 holds Python in this way
    while it connects a signal to a signal and in `disconnect`, so do neither in a thread.
    """

    def __init__(self, worker: Worker, parent: QObject) -> None:
        super().__init__(parent)
        self._worker = worker
        # Both go together, in the thread of the interface.
        worker.setParent(self)

    def run(self) -> None:
        self._worker.run()


class FileIOWorker(QObject):
    finished = Signal(object)
    failed = Signal(object)

    def __init__(self, operation: Callable[[], object]) -> None:
        super().__init__()
        self._operation = operation

    def run(self) -> None:
        try:
            result = self._operation()
        except Exception as exc:
            log.warning("File operation failed (%s)", type(exc).__name__)
            self.failed.emit(type(exc))
        else:
            self.finished.emit(result)


class TermExtractionWorker(QObject):
    finished = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        cloud: AiTranslator,
        content: str | SourceFile,
        source: Language,
        target: Language,
        budget: int = EXTRACT_TERMS_MAX_UNITS,
        *,
        thinking_level: ThinkingLevel = "low",
    ) -> None:
        super().__init__()
        self._cloud = cloud
        self._content = content
        self._source = source
        self._target = target
        self._budget = budget
        self._thinking_level: ThinkingLevel = thinking_level
        self._cancel = Event()

    def cancel(self) -> bool:
        self._cancel.set()
        return True

    def run(self) -> None:
        try:
            segments = (
                self._content.segments
                if isinstance(self._content, SourceFile)
                else (piece.text for piece in chunker.paragraphs(self._content))
            )
            request = extraction_request(
                segments,
                self._source,
                self._target,
                budget=self._budget,
                cancel=self._cancel,
                thinking_level=self._thinking_level,
            )
            response = self._cloud.extract_terms(
                request, cancel=self._cancel, in_file=isinstance(self._content, SourceFile)
            )
        except TranslationCancelledError:
            self.finished.emit(None)
        except Exception as exc:
            log.warning("Term extraction failed (%s)", type(exc).__name__)
            self.failed.emit(type(exc))
        else:
            self.finished.emit(None if self._cancel.is_set() else response)


@dataclass(frozen=True, slots=True)
class FileJobResult:
    preview: JobResult
    translations: tuple[str, ...] | None
    hyperlink_budget: int = 0
    source_preview: str | None = None
    # The images of the document, if the user wants them translated.
    pictures: TranslatedPictures | None = None

    def suffixes(self, source: SourceFile) -> tuple[str, ...]:
        """The formats that this translation can have, the best one first."""
        return source.suffixes(with_pictures=bool(self.pictures and self.pictures.translated))

    def picture_files(self, destination: Path) -> dict[str, bytes] | None:
        """The translated images for a file, or nothing if the user did not want them."""
        if self.pictures is None or destination.suffix.lower() == ".txt":
            return None
        return self.pictures.files()


class TranslationWorker(QObject):
    progress = Signal(int, int, str)
    provider_changed = Signal(str)
    dlx_rate_limited = Signal()
    # Which key a request to AI uses, and what it costs.
    request_reported = Signal(object)
    retry_wait_started = Signal(object, float, object)
    retry_wait_finished = Signal(object)
    chunk_failed = Signal(object, int)
    finished = Signal(object)
    failed = Signal()
    # How many images are read, of how many.
    pictures_read = Signal(int, int)
    history_saving = Signal()
    history_save_failed = Signal()

    def __init__(
        self,
        job: TranslationJob,
        content: str | SourceFile,
        source: Language,
        target: Language,
        formality: Formality,
        open_history: Callable[[], HistoryStore] | None = None,
        *,
        reads_pictures: bool = False,
    ) -> None:
        super().__init__()
        # What a translation with AI costs. The thread of the interface counts it.
        self.cost: JobCost | None = None
        self._job = job
        self._reads_pictures = reads_pictures
        self._content = content
        self._source = source
        self._target = target
        self._formality = formality
        self._open_history = open_history
        self._cancel = Event()
        self._completion_lock = Lock()
        self._finalizing = False
        self._failure_answered = Event()
        self._failure_action = FailureAction.CANCEL

    def cancel(self) -> bool:
        with self._completion_lock:
            if self._finalizing:
                return False
            self._cancel.set()
            self._failure_answered.set()
            return True

    def answer_failure(self, action: FailureAction) -> None:
        # The GUI calls this directly because run() occupies the worker thread.
        self._failure_action = action
        self._failure_answered.set()

    def _ask_about_failure(
        self, _chunk: Chunk, error: TranslationError, paragraphs: int
    ) -> FailureAction:
        self._failure_answered.clear()
        if self._cancel.is_set():
            return FailureAction.CANCEL
        self.chunk_failed.emit(error, paragraphs)
        self._failure_answered.wait()
        return self._failure_action

    def _report_rate_limit(self, provider: str) -> None:
        if provider == DLX_NAME:
            self.dlx_rate_limited.emit()

    def _report_retry(self, _attempt: int, delay: float, error: TranslationError) -> None:
        if delay > 0:
            self.retry_wait_started.emit(get_ident(), monotonic() + delay, type(error))

    def _finish_retry_wait(self) -> None:
        self.retry_wait_finished.emit(get_ident())

    def run(self) -> None:
        try:
            result = (
                self._translate_file(self._content)
                if isinstance(self._content, SourceFile)
                else self._translate_text(self._content, self.progress.emit)
            )
        except Exception as exc:
            # Exception messages from a provider may contain user text or credentials.
            log.error("Unexpected translation worker failure (%s)", type(exc).__name__)
            self.failed.emit()
        else:
            preview = result.preview if isinstance(result, FileJobResult) else result
            if preview.error is None:
                with self._completion_lock:
                    self._finalizing = True
                    cancelled = self._cancel.is_set()
                if cancelled and not preview.cancelled:
                    preview = replace(preview, cancelled=True)
                    result = (
                        replace(result, preview=preview, translations=None)
                        if isinstance(result, FileJobResult)
                        else preview
                    )
                history_saved = self._save_history(
                    preview, result.source_preview if isinstance(result, FileJobResult) else None
                )
                self.finished.emit(result)
                if not history_saved:
                    self.history_save_failed.emit()
            else:
                self.failed.emit()

    def _save_history(self, result: JobResult, source_preview: str | None = None) -> bool:
        if self._open_history is None or result.cancelled:
            return True
        providers = dict.fromkeys(name for name in result.chunk_providers if name is not None)
        if not providers:
            return True
        self.history_saving.emit()
        content = self._content
        try:
            self._open_history().add(
                source_lang=self._source,
                target_lang=self._target,
                source_text=source_preview
                if source_preview is not None
                else content.assemble(content.segments)
                if isinstance(content, SourceFile)
                else content,
                target_text=result.text,
                provider=", ".join(providers),
                file_name=content.path.name if isinstance(content, SourceFile) else None,
                annotations=result.annotations,
            )
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("Could not save translation history (%s)", type(exc).__name__)
            return False
        return True

    def _translate_text(self, text: str, on_progress: ProgressCallback) -> JobResult:
        return self._job.run(
            text,
            self._source,
            self._target,
            self._formality,
            cancel=self._cancel,
            on_progress=on_progress,
            on_failure=self._ask_about_failure,
            on_retry=self._report_retry,
            on_retry_finished=self._finish_retry_wait,
            on_provider=self.provider_changed.emit,
            on_rate_limit=self._report_rate_limit,
            on_request=self.request_reported.emit,
        )

    def _translate_file(self, source: SourceFile) -> FileJobResult:
        budget = 0
        segments, linked = source.segments, frozenset[int]()
        if source.docx_package is not None and isinstance(self._job.translator, BlockTranslator):
            segments, linked = source.ai_segments(self._job.chunk_budget)
            if linked:
                budget = self._job.chunk_budget
        own = len(segments)
        reading = self._read_pictures(source)
        if self._cancel.is_set():
            return FileJobResult(JobResult("", None, cancelled=True), None)
        if reading is not None:
            segments = (*segments, *reading.segments)
        translations: list[str] = []
        pictures: TranslatedPictures | None = None
        total = sum(bool(text.strip()) for text in segments)
        self.progress.emit(0, total, "")

        def report(processed: int, total: int, _text: str) -> None:
            self.progress.emit(processed, total, "")

        preview = self._job.run(
            "",
            self._source,
            self._target,
            self._formality,
            file_segments=segments,
            file_hyperlinks=linked,
            on_segment=translations.append,
            cancel=self._cancel,
            on_progress=report,
            on_failure=self._ask_about_failure,
            on_retry=self._report_retry,
            on_retry_finished=self._finish_retry_wait,
            on_provider=self.provider_changed.emit,
            on_rate_limit=self._report_rate_limit,
            on_request=self.request_reported.emit,
        )
        partial = preview.text[sum(map(len, translations)) :]

        def visible_translation(text: str, index: int) -> str:
            if index not in linked:
                return text
            if hyperlink_ids(text) == hyperlink_ids(segments[index]):
                return plain_hyperlink_text(text)
            return strip_residual_hyperlinks(text)

        visible_sources = [
            plain_hyperlink_text(text) if index in linked else text
            for index, text in enumerate(segments)
        ]
        visible_results = [
            visible_translation(text, index) for index, text in enumerate(translations)
        ]
        preview_text = source.assemble(
            visible_results, partial=visible_translation(partial, len(translations))
        )
        annotations = preview.annotations
        if annotations is not None:
            source_offset = target_offset = len(source.txt_prefix)
            adjusted = []
            for index, segment in enumerate(annotations.segments):
                adjusted.append(
                    replace(
                        segment,
                        source_start=source_offset,
                        target_start=target_offset,
                    )
                )
                separator = (
                    len(source.txt_separators[index]) if source.txt_separators is not None else 2
                )
                source_offset += len(source.render(index, visible_sources[index])) + separator
                target_offset += len(source.render(index, visible_results[index])) + separator
            annotations = replace(annotations, segments=tuple(adjusted))
        preview = replace(preview, text=preview_text, annotations=annotations)
        if reading is not None and len(translations) == len(segments):
            from dlx_tray.ui.document_pictures import TranslatedPictures

            pictures = TranslatedPictures(
                reading, translations[own:], complete=None not in preview.chunk_providers
            )
            if not preview.cancelled and preview.error is None:
                # Afterwards the count is final, and saving takes no longer than without them.
                pictures.files(self._cancel)
        return FileJobResult(
            preview,
            None if preview.cancelled or preview.error else tuple(translations[:own]),
            budget,
            source.assemble(visible_sources) if linked or len(segments) > own else None,
            pictures,
        )

    def _read_pictures(self, source: SourceFile) -> PictureReading | None:
        # A file whose images cannot be changed still says so.
        if not self._reads_pictures or not source.picture_count:
            return None
        from dlx_tray.ui.document_pictures import read_pictures

        try:
            return read_pictures(
                source.pictures,
                self._source,
                self._target,
                self._cancel,
                self.pictures_read.emit,
                beside=source.segments,
            )
        except OcrCancelledError:
            return None


type Worker = TranslationWorker | FileIOWorker | TermExtractionWorker


class SelectionWorker(TranslationWorker):
    """Translate a selected text, into the second language if it needs no translation."""

    redirected = Signal()

    def __init__(
        self,
        job: TranslationJob,
        text: str,
        target: Language,
        second: Language | None,
        open_history: Callable[[], HistoryStore] | None = None,
    ) -> None:
        super().__init__(job, text, Language.AUTO, target, Formality.DEFAULT, open_history)
        self._second = second

    @property
    def glossaries(self) -> tuple[TermGlossary, ...]:
        return self._job.default_options.term_glossaries

    def _translate_text(self, text: str, on_progress: ProgressCallback) -> JobResult:
        result = super()._translate_text(text, on_progress)
        if (
            self._second is None
            or result.cancelled
            or result.error is not None
            or not _is_already_in(self._target, text, result)
        ):
            return result
        # The history gets only the translation that the user sees.
        self._target = self._second
        self.redirected.emit()
        return super()._translate_text(text, on_progress)


def _is_already_in(target: Language, text: str, result: JobResult) -> bool:
    unchanged = result.text.split() == text.split()
    detected = result.detected_source
    if detected is None:
        return unchanged
    # The scripts of Chinese and the two kinds of Portuguese differ, so such a text can need one.
    differs = target.is_regional and target.base in (Language.ZH, Language.PT)
    return detected.base is target.base and (unchanged or not differs)
