"""Open, translate and export a file without depending on a view."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QTextDocument

from dlx_tray.core.models import PhilologicalNote
from dlx_tray.fileio.pdf_io import NoTextLayerError
from dlx_tray.fileio.translation import EmptyFileError, SourceFile, SourceOverwriteError
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.translation_controller import TranslationController
from dlx_tray.ui.workers import FileIOWorker, FileJobResult


class Confirmation(StrEnum):
    DISCARD = "discard"
    REPLACE = "replace"


class FileController(QObject):
    # The open file, its translation or its saved state changed.
    changed = Signal()
    # The translation controller now works on other documents.
    documents_changed = Signal()
    message_changed = Signal(str)
    # Questions for the user. The view replies with answer() or export().
    confirmation_requested = Signal(object, str)
    export_options_requested = Signal()

    def __init__(
        self,
        operations: Operations,
        translation: TranslationController,
        make_document: Callable[[], QTextDocument],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self._translation = translation
        self._make_document = make_document
        self._text_documents: tuple[QTextDocument, QTextDocument] | None = None
        self.file: SourceFile | None = None
        self.unsaved = False
        self._translations: tuple[str, ...] | None = None
        self._hyperlink_budget = 0
        self._notes: tuple[tuple[PhilologicalNote, ...], ...] = ()
        self._confirmed: Callable[[], None] | None = None
        self._destination: Path | None = None
        translation.started.connect(self._forget_translation)
        translation.file_finished.connect(self._keep_translation)

    @property
    def can_save(self) -> bool:
        return self._translations is not None and not self._operations.is_busy

    @property
    def can_close(self) -> bool:
        return self.file is not None and not self._operations.is_busy

    # Questions

    def _ask(self, question: Confirmation, name: str, confirmed: Callable[[], None]) -> None:
        self._confirmed = confirmed
        self.confirmation_requested.emit(question, name)

    def answer(self, accepted: bool) -> None:
        confirmed, self._confirmed = self._confirmed, None
        if accepted and confirmed is not None:
            confirmed()

    def when_discardable(self, action: Callable[[], None]) -> None:
        """Run the action once no unsaved translation stands in its way."""
        if self.unsaved:
            self._ask(Confirmation.DISCARD, "", action)
        else:
            action()

    # Open and close

    def open(self, path: Path) -> None:
        if not self._operations.is_busy:
            self.when_discardable(partial(self._read, path))

    def _read(self, path: Path) -> None:
        worker = FileIOWorker(partial(SourceFile.read, path))
        worker.finished.connect(self._show_opened)
        worker.failed.connect(self._show_open_failure)
        self._start(worker, self.tr("Opening file…"))

    def _start(self, worker: FileIOWorker, label: str) -> None:
        self.message_changed.emit("")
        self._operations.start(worker, label, cancellable=False)

    @Slot(object)
    def _show_opened(self, source: SourceFile) -> None:
        translation = self._translation
        self.file = source
        self._forget_translation()
        if self._text_documents is None:
            # The text draft keeps its contents and undo history while a file is open.
            self._text_documents = translation.source_document, translation.result_document
            documents = self._make_document(), self._make_document()
        else:
            documents = translation.source_document, translation.result_document
        translation.show_file(source, *documents)
        self.documents_changed.emit()
        translation.replace_text(documents[0], source.assemble(source.segments))
        documents[1].clear()
        translation.clear_status()
        self.message_changed.emit("")

    @Slot(object)
    def _show_open_failure(self, error: type[Exception]) -> None:
        if issubclass(error, NoTextLayerError):
            message = self.tr("This PDF has no extractable text layer.")
        elif issubclass(error, EmptyFileError):
            message = self.tr("The file contains no text to translate.")
        else:
            message = self.tr("Could not open the file. Check its format and access permissions.")
        self.message_changed.emit(message)

    def close(self, then: Callable[[], None] | None = None) -> None:
        """Return to the text draft and continue with an action that needs it."""
        if self._operations.is_busy:
            return
        if self.file is None:
            if then is not None:
                then()
            return

        def confirmed() -> None:
            self._show_text()
            if then is not None:
                then()

        self.when_discardable(confirmed)

    def _show_text(self) -> None:
        translation = self._translation
        assert self._text_documents is not None
        previews = translation.source_document, translation.result_document
        self.file = None
        self._forget_translation()
        translation.show_file(None, *self._text_documents)
        self._text_documents = None
        self.documents_changed.emit()
        for preview in previews:
            preview.deleteLater()
        translation.clear_status()
        self.message_changed.emit("")

    # Translation

    @Slot()
    def _forget_translation(self) -> None:
        self._destination = None
        self._translations = None
        self._notes = ()
        self.unsaved = False
        self.changed.emit()

    @Slot(object)
    def _keep_translation(self, result: FileJobResult) -> None:
        self._translations = result.translations
        self._hyperlink_budget = result.hyperlink_budget
        self._notes = result.preview.segment_notes
        self.unsaved = result.translations is not None
        self.changed.emit()

    # Save

    @property
    def output_suffixes(self) -> tuple[str, ...]:
        return self.file.output_suffixes if self.file is not None else ()

    @property
    def suggested_destination(self) -> Path:
        assert self.file is not None
        return self.file.path.with_name(
            self.tr("{name}-translated{extension}").format(
                name=self.file.path.stem, extension=self.output_suffixes[0]
            )
        )

    def save(self, destination: Path, extension: str) -> None:
        """Save to a path from a file dialog. The extension applies when the path has none."""
        if not self.can_save:
            return
        if not destination.suffix:
            destination = destination.with_suffix(extension)
            # The native dialog confirmed the entered path, before the extension was appended.
            if destination.exists():
                self._ask(
                    Confirmation.REPLACE, destination.name, partial(self._save_as, destination)
                )
                return
        self._save_as(destination)

    def _save_as(self, destination: Path) -> None:
        suffix = destination.suffix.lower()
        if suffix not in self.output_suffixes:
            self.message_changed.emit(
                self.tr("Choose a supported file extension ({extensions}).").format(
                    extensions=", ".join(self.output_suffixes)
                )
            )
            return
        self._destination = destination
        if suffix == ".docx" and any(self._notes):
            self.export_options_requested.emit()
        else:
            self.export(with_notes=False)

    def export(self, *, with_notes: bool) -> None:
        """Write the chosen destination, after the Word options if they were requested."""
        source, translations, destination = self.file, self._translations, self._destination
        self._destination = None
        if not self.can_save or source is None or translations is None or destination is None:
            return
        worker = FileIOWorker(
            partial(
                source.save,
                destination,
                translations,
                segment_notes=self._notes if with_notes else (),
                include_notes_comments=with_notes,
                hyperlink_budget=self._hyperlink_budget,
            )
        )
        worker.finished.connect(self._show_saved)
        worker.failed.connect(self._show_save_failure)
        self._start(worker, self.tr("Saving translation…"))

    @Slot()
    def _show_saved(self) -> None:
        self.unsaved = False
        self.changed.emit()
        self.message_changed.emit(self.tr("Translation saved."))

    @Slot(object)
    def _show_save_failure(self, error: type[Exception]) -> None:
        self.message_changed.emit(
            self.tr("Choose a different name to keep the original file.")
            if issubclass(error, SourceOverwriteError)
            else self.tr("Could not save the translation. Check the destination and try again.")
        )
