"""Manage saved glossaries and document terms without depending on a view."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, Signal, Slot

from dlx_tray.contracts.cloud_v1 import EXTRACT_TERMS_MAX_UNITS, ExtractTermsResponse
from dlx_tray.core.models import (
    CloudAuthError,
    CloudQuotaExceededError,
    GlossaryEntry,
    Language,
    TermGlossary,
)
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.services.glossary import Glossary, GlossaryFormatError, GlossaryStore
from dlx_tray.ui.operations import Operations, Worker
from dlx_tray.ui.workers import TermExtractionWorker

log = logging.getLogger(__name__)

type GlossarySelection = tuple[Glossary, tuple[GlossaryEntry, ...]]
type TranslationSnapshot = tuple[str | SourceFile, Language, Language]


class _StoreTask[T](QThread):
    def __init__(self, parent: QObject, operation: Callable[[], T]) -> None:
        super().__init__(parent)
        self._operation = operation
        self.result: tuple[T] | None = None
        self.error: type[Exception] | None = None

    def run(self) -> None:
        try:
            self.result = (self._operation(),)
        except Exception as exc:
            self.error = type(exc)
            log.warning("Glossary operation failed (%s)", self.error.__name__)


def _saved_id(glossary: Glossary) -> int:
    assert glossary.id is not None
    return glossary.id


class GlossaryLibrary(QObject):
    """List and change saved glossaries, one operation at a time."""

    # Availability or the message changed.
    changed = Signal()
    # The list was replaced. The argument is the row to select, or -1.
    listed = Signal(int)
    # A glossary got new contents, or None after deletion.
    glossary_changed = Signal(int, object)

    def __init__(self, path: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._store = partial(GlossaryStore, path)
        self._task: QThread | None = None
        self.glossaries: tuple[Glossary, ...] = ()
        self.message = ""
        application = QCoreApplication.instance()
        assert application is not None
        application.aboutToQuit.connect(self.wait)

    @property
    def is_busy(self) -> bool:
        return self._task is not None

    @Slot()
    def wait(self) -> None:
        if self._task is not None:
            self._task.wait()

    def _run[T](self, operation: Callable[[], T], success: Callable[[T], None]) -> None:
        assert self._task is None
        task = _StoreTask(self, operation)
        self._task = task
        self.message = self.tr("Working…")
        self.changed.emit()

        def finished() -> None:
            task.wait()
            self._task = None
            # Qt crashes if the library is destroyed first and takes the task with it.
            task.setParent(None)
            task.deleteLater()
            if task.result is None:
                self.message = (
                    self.tr("The glossary file or its entries are invalid.")
                    if task.error is not None and issubclass(task.error, GlossaryFormatError)
                    else self.tr("Could not complete the glossary operation.")
                )
                self.changed.emit()
                return
            self.message = ""
            self.changed.emit()
            success(*task.result)

        task.finished.connect(finished, Qt.ConnectionType.QueuedConnection)
        task.start()

    def refresh(self, selected_id: int | None = None) -> None:
        def update(glossaries: tuple[Glossary, ...]) -> None:
            self.glossaries = glossaries
            ids = [glossary.id for glossary in glossaries]
            row = ids.index(selected_id) if selected_id in ids else 0
            self.listed.emit(row if glossaries else -1)

        self._run(lambda: self._store().list(), update)

    def load_entries(
        self, glossary: Glossary, loaded: Callable[[tuple[GlossaryEntry, ...]], None]
    ) -> None:
        glossary_id = _saved_id(glossary)
        self._run(lambda: self._store().entries(glossary_id), loaded)

    def save(
        self,
        glossary: Glossary,
        entries: tuple[GlossaryEntry, ...],
        saved: Callable[[], None] | None = None,
    ) -> None:
        """Save a glossary, then list the glossaries again or run the given action."""

        def finished(updated: Glossary) -> None:
            self.glossary_changed.emit(_saved_id(updated), (updated, entries))
            if saved is not None:
                saved()
            else:
                self.refresh(updated.id)

        self._run(lambda: self._store().save(glossary, entries), finished)

    def delete(self, glossary: Glossary) -> None:
        glossary_id = _saved_id(glossary)

        def deleted(_result: None) -> None:
            self.glossary_changed.emit(glossary_id, None)
            self.refresh()

        self._run(lambda: self._store().delete(glossary_id), deleted)

    def import_file(self, path: Path, glossary: Glossary) -> None:
        self._run(
            lambda: self._store().import_file(path, glossary),
            lambda saved: self.refresh(saved.id),
        )

    def export_file(self, glossary: Glossary, path: Path) -> None:
        glossary_id = _saved_id(glossary)

        def exported(_result: object) -> None:
            self.message = self.tr("Glossary exported.")
            self.changed.emit()

        self._run(lambda: self._store().export_file(glossary_id, path), exported)

    def merge(
        self,
        glossary: Glossary,
        terms: tuple[GlossaryEntry, ...],
        merged: Callable[[], None],
    ) -> None:
        glossary_id = _saved_id(glossary)

        def merge() -> tuple[GlossaryEntry, ...]:
            store = self._store()
            store.merge(glossary_id, terms)
            return store.entries(glossary_id)

        def finished(entries: tuple[GlossaryEntry, ...]) -> None:
            self.glossary_changed.emit(glossary_id, (glossary, entries))
            merged()

        self._run(merge, finished)


class GlossaryController(QObject):
    """Hold the glossary chosen for translation and extract document terms."""

    changed = Signal()
    message_changed = Signal(str)
    settings_requested = Signal()
    # The content with its languages, and the extracted terms to review.
    terms_extracted = Signal(object, object)

    def __init__(
        self, operations: Operations, path: Path | None, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self.path = path
        self.active: GlossarySelection | None = None
        self._cloud: CloudAiTranslator | None = None
        self._budget = EXTRACT_TERMS_MAX_UNITS
        self._snapshot: TranslationSnapshot | None = None
        self._response: ExtractTermsResponse | None = None
        operations.cancelled.connect(self._forget_request)
        operations.stopped.connect(self._stopped)

    def set_provider(self, cloud: CloudAiTranslator | None, budget: int) -> None:
        self._cloud = cloud
        self._budget = budget
        self.changed.emit()

    @property
    def active_id(self) -> int | None:
        return self.active[0].id if self.active is not None else None

    def applies_to(self, source: Language, target: Language) -> bool:
        return self.active is not None and self.active[0].supports(source, target)

    def terms(self, source: Language, target: Language) -> tuple[GlossaryEntry, ...]:
        active = self.active
        return active[1] if active is not None and self.applies_to(source, target) else ()

    @property
    def term_glossaries(self) -> tuple[TermGlossary, ...]:
        """What the user chose, for a translation outside the AI mode."""
        if self.active is None:
            return ()
        glossary, entries = self.active
        return (TermGlossary(glossary.source, glossary.target, entries),)

    def use(self, selection: GlossarySelection | None) -> None:
        self.active = selection
        self.changed.emit()

    @Slot(int, object)
    def update_saved(self, glossary_id: int, selection: GlossarySelection | None) -> None:
        """Keep the active glossary in step with a change in the library."""
        if self.active is not None and self.active_id == glossary_id:
            self.use(selection)

    def extract(
        self, content: str | SourceFile, source: Language, target: Language, *, deep: bool
    ) -> None:
        if self.path is None or self._operations.is_busy:
            return
        if self._cloud is None:
            self.settings_requested.emit()
            return
        if isinstance(content, str) and not content.strip():
            return
        self._snapshot = (content, source, target)
        worker = TermExtractionWorker(
            self._cloud,
            content,
            source,
            target,
            self._budget,
            thinking_level="medium" if deep else "low",
        )
        worker.finished.connect(self._keep_response)
        worker.failed.connect(self._show_failure)
        self.message_changed.emit("")
        self._operations.start(worker, self.tr("Extracting document terms…"), cancellable=True)

    @Slot(object)
    def _keep_response(self, response: ExtractTermsResponse | None) -> None:
        self._response = response

    @Slot(object)
    def _show_failure(self, error: type[Exception]) -> None:
        if self._snapshot is None:
            return
        if issubclass(error, CloudAuthError):
            message = self.tr("Cloud AI rejected the token. Check it in Settings.")
        elif issubclass(error, CloudQuotaExceededError):
            message = self.tr("The Cloud AI quota has been reached.")
        else:
            message = self.tr("Could not extract document terms.")
        self.message_changed.emit(message)

    @Slot()
    def _forget_request(self) -> None:
        self._snapshot = None

    @Slot(object)
    def _stopped(self, worker: Worker) -> None:
        snapshot, response = self._snapshot, self._response
        self._snapshot = self._response = None
        if snapshot is not None and response is not None:
            self.terms_extracted.emit(snapshot, response)
