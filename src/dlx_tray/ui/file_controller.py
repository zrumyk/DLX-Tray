"""Open, translate and export a file without depending on a view."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QTextDocument

from dlx_tray.core.models import Language, MissingTerm, PhilologicalNote, TermGlossary
from dlx_tray.fileio.translation import SourceFile, SourceOverwriteError
from dlx_tray.ui.explorer import select_in_explorer
from dlx_tray.ui.file_queue import FileQueue
from dlx_tray.ui.opened_file import OpenedFile, describe_size, file_kind, open_failure_text
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.recovery_controller import Recovery
from dlx_tray.ui.term_changes import Shown
from dlx_tray.ui.translation_controller import MadeWith, TranslationController
from dlx_tray.ui.workers import FileIOWorker, FileJobResult

if TYPE_CHECKING:
    from dlx_tray.ui.document_pictures import TranslatedPictures


class Confirmation(StrEnum):
    DISCARD = "discard"
    REPLACE = "replace"


@dataclass(frozen=True, slots=True)
class _Translated:
    result: FileJobResult
    translations: tuple[str, ...]
    source: Language
    target: Language
    detected: Language | None
    made_with: MadeWith | None


class FileController(QObject):
    # The open file, its translation or its saved state changed.
    changed = Signal()
    # The file changed, or a running operation blocks its actions.
    state_changed = Signal()
    # The translation controller now works on other documents.
    documents_changed = Signal()
    message_changed = Signal(str)
    # Questions for the user. The view replies with answer() or export().
    confirmation_requested = Signal(object, str)
    export_options_requested = Signal()
    # Whether a request to save ended with a written file.
    save_ended = Signal(bool)

    def __init__(
        self,
        operations: Operations,
        translation: TranslationController,
        make_document: Callable[[], QTextDocument],
        parent: QObject | None = None,
        *,
        recovery: Recovery | None = None,
    ) -> None:
        super().__init__(parent)
        self._recovery = recovery
        self._operations = operations
        self._translation = translation
        self._make_document = make_document
        # The text draft keeps its contents and undo history while a file is open.
        self._text_documents = translation.source_document, translation.result_document
        # A file has no text on its page, so these stay empty.
        self._empty_documents: tuple[QTextDocument, QTextDocument] | None = None
        # Views with one editor pair show the file whenever there is one.
        self._shown: bool | None = None
        self._aside = False
        self.file: SourceFile | None = None
        self._unsaved = False
        # Several files have their own list, and then no single one is open.
        self.queue = FileQueue(operations, recovery, self._name_for, self)
        self.queue.changed.connect(self.changed)
        self.queue.save_ended.connect(self._end_save_all)
        self._details = ""
        # How far the reading of the images is, while it runs.
        self._reading = ""
        self._translated: _Translated | None = None
        self._lacks_terms = False
        # The glossaries that `lacks_terms` is about.
        self._hinted: tuple[TermGlossary, ...] = ()
        self._translating = False
        self._opening = ""
        self._format = ""
        self._saving = Path()
        # Where the translation was saved, for "Show in folder".
        self._saved: Path | None = None
        self._problem = ""
        self._confirmed: Callable[[], None] | None = None
        # Between the chosen path and the end of the writing.
        self._naming = False
        self._destination: Path | None = None
        translation.started.connect(self._replace_translation)
        translation.languages_changed.connect(self.changed)
        operations.stopped.connect(self._stopped)
        translation.pictures_read.connect(self._show_reading)
        translation.file_finished.connect(self._keep_translation)
        self.changed.connect(self.state_changed)
        operations.busy_changed.connect(self.state_changed)

    @property
    def unsaved(self) -> bool:
        """Whether a finished translation would be lost, of the open file or of the list."""
        return self._unsaved or self.queue.unsaved

    @unsaved.setter
    def unsaved(self, unsaved: bool) -> None:
        self._unsaved = unsaved

    @qt_property(bool, notify=changed)
    def has_unsaved(self) -> bool:
        return self.unsaved

    @property
    def unsaved_names(self) -> list[str]:
        names = [self.file.path.name] if self._unsaved and self.file is not None else []
        return names + self.queue.unsaved_names

    @qt_property(bool, notify=state_changed)
    def can_save(self) -> bool:
        return self._translated is not None and not self._operations.is_busy

    @qt_property(bool, notify=state_changed)
    def can_close(self) -> bool:
        return self.file is not None and not self._operations.is_busy

    @qt_property(QObject)
    def file_queue(self) -> QObject:
        return self.queue

    @qt_property(str, notify=changed)
    def file_name(self) -> str:
        return self.file.path.name if self.file is not None else ""

    @qt_property(bool, notify=changed)
    def compares_words(self) -> bool:
        """Whether formulas of a workbook can give another result after the translation."""
        return self.file is not None and self.file.compares_words

    @qt_property(bool, notify=changed)
    def lacks_terms(self) -> bool:
        """Whether glossary terms of the source are not in the translation."""
        return self._lacks_terms

    @qt_property(str, notify=changed)
    def progress(self) -> str:
        """How far the open file got: new, translating, unsaved or saved."""
        if self._translating:
            return "translating"
        if self._translated is None:
            return "new"
        # Another format has not been saved yet, but nothing would be lost.
        return "saved" if self._saved is not None and not self._differs_from_saved else "unsaved"

    @property
    def _differs_from_saved(self) -> bool:
        return self._saved is None or self._saved.suffix.lower() != self._format

    @qt_property(str, notify=changed)
    def opening_name(self) -> str:
        """The file that is being read, while no other one is open."""
        return self._opening if self.file is None else ""

    @qt_property(str, notify=changed)
    def details(self) -> str:
        """The length of the text and the size of the file."""
        return self._details

    @qt_property(str, notify=changed)
    def kind(self) -> str:
        return file_kind(self.file.path.suffix) if self.file is not None else ""

    @qt_property(str, notify=changed)
    def result_kind(self) -> str:
        return file_kind(self._format)

    @qt_property(str, notify=changed)
    def result_name(self) -> str:
        """The name that the user chose, or the one that will be suggested."""
        if self.file is None:
            return ""
        if self._saved is not None and not self._differs_from_saved:
            return self._saved.name
        return self.suggested_destination.name

    @qt_property(str, notify=changed)
    def problem(self) -> str:
        """Why the last file could not be opened or saved."""
        return self._problem

    # Images of a document

    @qt_property(bool, notify=changed)
    def translates_pictures(self) -> bool:
        return self._translation.translates_pictures

    @Slot(bool)
    def translate_pictures(self, translates: bool) -> None:
        if not self._operations.is_busy and translates != self.translates_pictures:
            self._translation.translates_pictures = translates
            self.queue.set_pictures(translates)
            self.changed.emit()

    @qt_property(int, notify=changed)
    def pictures(self) -> int:
        """How many different images the open file has."""
        return self.file.picture_count if self.file is not None else 0

    @qt_property(bool, notify=changed)
    def only_pictures(self) -> bool:
        return self.file is not None and not self.file.segments

    @qt_property(bool, notify=changed)
    def needs_pictures(self) -> bool:
        """Whether nothing can be translated before the user ticks the images."""
        return self.only_pictures and not self.translates_pictures

    @qt_property(str, notify=changed)
    def reading(self) -> str:
        return self._reading

    @Slot(int, int)
    def _show_reading(self, number: int, total: int) -> None:
        text = self.tr("Reading the text in images: {number} of {total}")
        self._reading = text.format(number=number, total=total) if number < total else ""
        self.changed.emit()

    @property
    def _translated_pictures(self) -> TranslatedPictures | None:
        return self._translated.result.pictures if self._translated is not None else None

    @qt_property(int, notify=changed)
    def pictures_translated(self) -> int:
        """How many images have a translation, or -1 if nobody asked for it."""
        pictures = self._translated_pictures
        return pictures.translated if pictures is not None else -1

    @qt_property("QVariantList", notify=changed)
    def pictures_left(self) -> list[dict[str, object]]:
        """The images that stay as they are."""
        pictures = self._translated_pictures
        if self.file is None or pictures is None:
            return []
        texts = {
            "wordless": (
                self.tr("images without words"),
                self.tr("Photos, drawings, and pictures with nothing but numbers."),
            ),
            "logos": (
                self.tr("logos"),
                self.tr("A few words beside an emblem, or in a header or footer, are a name."),
            ),
            "unsure": (
                self.tr("images that are hard to read"),
                self.tr("The app is not sure of their text or its language."),
            ),
            "same": (
                self.tr("images that need no translation"),
                self.tr("Their text is in the target language, or its translation is the same."),
            ),
            "slow": (
                self.tr("images that take too long"),
                self.tr("Translate them one by one on the Images page."),
            ),
            "vectors": (
                self.tr("drawings in EMF, WMF or SVG"),
                self.tr("The app cannot change such drawings."),
            ),
            "animations": (
                self.tr("animations"),
                self.tr("The app cannot change moving images."),
            ),
            "unreadable": (
                self.tr("other images"),
                self.tr("They are damaged, too large, or in a format that the app does not read."),
            ),
        }
        counts = Counter(dict(self.file.pictures_left))
        counts.update(dict(pictures.left))
        return [
            {"count": counts[kind], "name": name, "reason": reason}
            for kind, (name, reason) in texts.items()
            if counts[kind]
        ]

    @qt_property("QVariantList", notify=changed)
    def left(self) -> list[dict[str, object]]:
        """What stays in the original language because the app cannot translate it."""
        if self.file is None:
            return []
        texts = {
            "formulas": (self.tr("formulas"), self.tr("They stay as they were.")),
            "fields": (
                self.tr("fields, such as the contents and references"),
                self.tr("Word writes them anew: Ctrl+A, then F9."),
            ),
            "comments": (self.tr("comments"), self.tr("They belong to their authors.")),
            "charts": (self.tr("charts"), self.tr("Change their texts in the program itself.")),
            "diagrams": (self.tr("SmartArt"), self.tr("Change its texts in the program itself.")),
            "choices": (
                self.tr("lists and placeholders of forms"),
                self.tr("Their texts have to match the choices."),
            ),
            "boxes": (self.tr("text boxes"), self.tr("The app translates only the cells.")),
            "other": (
                self.tr("other parts"),
                self.tr("WordArt, watermarks, embedded documents and small notes over letters."),
            ),
        }
        return [
            {"count": count, "name": texts[kind][0], "reason": texts[kind][1]}
            for kind, count in self.file.left
        ]

    @qt_property(int, notify=changed)
    def skipped(self) -> int:
        """How many parts are still in the source language."""
        done = self._translated
        return done.result.preview.chunk_providers.count(None) if done is not None else 0

    @qt_property(bool, notify=changed)
    def other_language(self) -> bool:
        """Whether the languages were changed after the translation."""
        done = self._translated
        if done is None:
            return False
        source, target = self._translation.languages
        return target != done.target or source not in (done.source, done.detected)

    @qt_property(bool, notify=changed)
    def other_target(self) -> bool:
        done = self._translated
        return done is not None and self._translation.languages[1] != done.target

    @property
    def translated_into(self) -> Language | None:
        return self._translated.target if self._translated is not None else None

    # Formats

    @qt_property("QVariantList", notify=changed)
    def formats(self) -> list[dict[str, str]]:
        if self.file is None:
            return []
        own = self.file.path.suffix.lower()
        return [
            {"code": suffix, "name": self._format_name(suffix, is_own=suffix == own)}
            for suffix in self.file.output_suffixes
        ]

    def _format_name(self, suffix: str, *, is_own: bool) -> str:
        if is_own:
            text = self.tr("{format} · as the original")
        elif suffix == ".txt":
            text = self.tr("{format} · only the text")
        else:
            text = self.tr("{format} · Word document")
        return text.format(format=file_kind(suffix).upper())

    @qt_property(str, notify=changed)
    def format(self) -> str:
        return self._format

    @Slot(str)
    def choose_format(self, suffix: str) -> None:
        if suffix in self.output_suffixes and suffix != self._format:
            self._format = suffix
            self._problem = ""
            self.changed.emit()

    # Documents

    @property
    def _documents(self) -> tuple[QTextDocument, QTextDocument]:
        if self._empty_documents is None:
            self._empty_documents = self._make_document(), self._make_document()
        return self._empty_documents

    def show_file(self, shown: bool) -> None:
        """Choose between the file and the text draft in views that show them separately."""
        self._shown = shown
        self._aside = False
        if not self._operations.is_busy:
            self._select_documents()

    @property
    def is_shown(self) -> bool:
        """Whether the Files page is open."""
        return bool(self._shown) and not self._aside

    @property
    def is_aside(self) -> bool:
        """Whether another page than Text and Files has the languages."""
        return self._aside

    def show_neither(self) -> None:
        """Another page has the languages, so its choice must not change or send the draft."""
        self._aside = True
        if not self._operations.is_busy:
            self._select_documents()

    @Slot()
    def _stopped(self) -> None:
        if self._translating or self._opening:
            self._translating = False
            self._reading = ""
            self._opening = ""
            self.changed.emit()
        self._select_documents()

    def _select_documents(self) -> None:
        """Let the translation controller work on what the user sees."""
        translation = self._translation
        file = None if self._shown is False or self._aside else self.file
        # Without a file its page works on empty documents, never on the hidden draft.
        hides_text = file is not None or self._shown or self._aside
        documents = self._documents if hides_text else self._text_documents
        if translation.source_file is file and translation.source_document is documents[0]:
            return
        translation.show_file(file, *documents)
        self.documents_changed.emit()

    # Questions

    def _ask(self, question: Confirmation, name: str, confirmed: Callable[[], None]) -> None:
        self._confirmed = confirmed
        self.confirmation_requested.emit(question, name)

    def answer(self, accepted: bool) -> None:
        confirmed, self._confirmed = self._confirmed, None
        if accepted and confirmed is not None:
            confirmed()
        elif self._naming:
            self._end_save(written=False)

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

    def open_all(self, paths: Sequence[Path]) -> None:
        """Open one file on its own page, and several ones as a list. A list only grows."""
        paths = [*dict.fromkeys(paths)]
        if self._operations.is_busy or not paths:
            return
        if self.queue.active:
            self.queue.add(paths)
        elif len(paths) == 1:
            self.open(paths[0])
        else:

            def confirmed() -> None:
                if self.file is not None:
                    self._show_text()
                self._problem = ""
                self.queue.add(paths)

            self.when_discardable(confirmed)

    def _read(self, path: Path) -> None:
        self.queue.discard()
        worker = FileIOWorker(partial(OpenedFile.read, path))
        worker.finished.connect(self._show_opened)
        worker.failed.connect(self._show_open_failure)
        self._opening = path.name
        self._start(worker, self.tr("Opening file…"))

    def _start(self, worker: FileIOWorker, label: str) -> None:
        self.message_changed.emit("")
        self._problem = ""
        self.changed.emit()
        self._operations.start(worker, label, cancellable=False)

    def _show_problem(self, message: str, name: str = "") -> None:
        self._problem = f"{name}: {message}" if name else message
        self.changed.emit()
        self.message_changed.emit(message)

    @Slot(object)
    def _show_opened(self, opened: OpenedFile) -> None:
        translation = self._translation
        self.file = opened.source
        self._format = opened.source.output_suffixes[0]
        self._details = self.tr("Characters: {chars} · {size}").format(
            chars=opened.characters, size=describe_size(opened.size)
        )
        if self.pictures:
            self._details = self.tr("Characters: {chars} · images: {images} · {size}").format(
                chars=opened.characters, images=self.pictures, size=describe_size(opened.size)
            )
        self._forget_translation()
        self._select_documents()
        translation.forget_detected(self._documents[0])
        self.message_changed.emit("")

    @Slot(object)
    def _show_open_failure(self, error: type[Exception]) -> None:
        self._show_problem(open_failure_text(error), self._opening)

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
        self.file = None
        self._problem = ""
        self._forget_translation()
        self._select_documents()
        translation.clear_status()
        self.message_changed.emit("")

    # Translation

    @Slot()
    def _replace_translation(self) -> None:
        # A translation of the text draft leaves the file alone.
        if self._translation.source_file is not None:
            self._translating = True
            self._problem = ""
            self._forget_translation()

    def _forget_translation(self) -> None:
        self._destination = self._saved = None
        self._translated = None
        self._lacks_terms = False
        self.unsaved = False
        self.forget_copy()
        self.changed.emit()

    def forget_copy(self) -> None:
        """The translation is saved, or the user wants to lose it."""
        if self._recovery is not None:
            self._recovery.drop()

    def forget_copies(self) -> None:
        """The user has agreed to lose every translation."""
        self.forget_copy()
        self.queue.forget_copies()

    def _keep_copy(self, source: SourceFile, done: _Translated) -> None:
        """The app can end before the user saves the file."""
        if self._recovery is None:
            return
        notes = done.result.preview.segment_notes
        self._recovery.keep(
            self.suggested_name(source.output_suffixes[0]),
            source.path,
            partial(_export, source, done, notes),
        )

    @Slot(object)
    def _keep_translation(self, result: FileJobResult) -> None:
        self._translating = False
        self._reading = ""
        if result.translations is not None:
            translation = self._translation
            made_with = translation.glossaries_of(result.preview)
            self._translated = _Translated(
                result,
                result.translations,
                *translation.languages,
                result.preview.detected_source,
                made_with,
            )
            self._hinted = made_with.glossaries if made_with is not None else ()
            self._lacks_terms = bool(result.preview.missing_terms)
            self.unsaved = True
            if self.file is not None:
                self._keep_copy(self.file, self._translated)
        self.changed.emit()

    @property
    def shown(self) -> Shown | None:
        """The translation, for the comparison with the glossaries of now."""
        done, file = self._translated, self.file
        if done is None or file is None or done.made_with is None or self.other_language:
            return None
        return Shown(
            done,
            done.source,
            done.target,
            done.detected,
            done.made_with,
            self._hinted,
            lambda: (
                (*file.segments, *(done.result.pictures.segments if done.result.pictures else ())),
                done.result.preview.text,
            ),
        )

    def show_missing_terms(
        self, terms: tuple[MissingTerm, ...], glossaries: tuple[TermGlossary, ...]
    ) -> None:
        self._lacks_terms = bool(terms)
        self._hinted = glossaries
        self.changed.emit()

    # Save

    @property
    def output_suffixes(self) -> tuple[str, ...]:
        """The chosen format goes first, because the dialog of Windows begins with it."""
        if self.file is None:
            return ()
        return tuple(sorted(self.file.output_suffixes, key=lambda item: item != self._format))

    @property
    def suggested_destination(self) -> Path:
        assert self.file is not None
        return self.file.path.with_name(self.suggested_name(self._format))

    def suggested_name(self, suffix: str) -> str:
        assert self.file is not None
        return self._name_for(self.file.path, suffix)

    def _name_for(self, path: Path, suffix: str) -> str:
        own = path.suffix
        # The extension of the original keeps its capitals.
        return self.tr("{name}-translated{extension}").format(
            name=path.stem, extension=own if own.lower() == suffix else suffix
        )

    def save(self, destination: Path, extension: str) -> None:
        """Save to a path from a file dialog. The extension applies when the path has none."""
        if not self.can_save:
            self.save_ended.emit(False)
            return
        self._naming = True
        self._problem = ""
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
            self._show_problem(
                self.tr("Choose a supported file extension ({extensions}).").format(
                    extensions=", ".join(self.output_suffixes)
                )
            )
            self._end_save(written=False)
            return
        self._destination = destination
        if suffix == ".docx" and any(self._notes):
            self.export_options_requested.emit()
        else:
            self.export(with_notes=False)

    def export(self, *, with_notes: bool) -> None:
        """Write the chosen destination, after the Word options if they were requested."""
        source, done, destination = self.file, self._translated, self._destination
        self._destination = None
        if not self.can_save or source is None or done is None or destination is None:
            self._end_save(written=False)
            return
        worker = FileIOWorker(
            partial(_export, source, done, self._notes if with_notes else (), destination)
        )
        self._saving = destination
        worker.finished.connect(self._show_saved)
        worker.failed.connect(self._show_save_failure)
        self._start(worker, self.tr("Saving translation…"))

    @property
    def _notes(self) -> tuple[tuple[PhilologicalNote, ...], ...]:
        return self._translated.result.preview.segment_notes if self._translated else ()

    @Slot()
    def _show_saved(self) -> None:
        self.unsaved = False
        self.forget_copy()
        self._saved = self._saving
        self._format = self._saving.suffix.lower()
        self.changed.emit()
        self.message_changed.emit(self.tr("Translation saved."))
        self._end_save(written=True)

    @Slot(object)
    def _show_save_failure(self, error: type[Exception]) -> None:
        self._show_problem(
            self.tr("Choose a different name to keep the original file.")
            if issubclass(error, SourceOverwriteError)
            else self.tr("Could not save the translation. Check the destination and try again.")
        )
        self._end_save(written=False)

    def cancel_export(self) -> None:
        """The user refused the Word options, so nothing is written."""
        self._destination = None
        self._end_save(written=False)

    @Slot(bool)
    def _end_save_all(self, written: bool) -> None:
        self.save_ended.emit(written)

    def _end_save(self, *, written: bool) -> None:
        self._naming = False
        self.save_ended.emit(written)

    @Slot()
    def show_in_folder(self) -> None:
        if self._saved is None:
            return
        if not self._saved.exists():
            self._show_problem(self.tr("The saved file is no longer in its folder."))
            return
        try:
            select_in_explorer(self._saved)
        except OSError:
            self._show_problem(self.tr("Could not open the folder."))


def _export(
    source: SourceFile,
    done: _Translated,
    notes: Sequence[tuple[PhilologicalNote, ...]],
    destination: Path,
) -> None:
    """Write a translation in the thread of a worker, which also draws the images."""
    source.save(
        destination,
        done.translations,
        segment_notes=notes,
        include_notes_comments=any(notes),
        hyperlink_budget=done.result.hyperlink_budget,
        pictures=done.result.picture_files() if destination.suffix.lower() != ".txt" else None,
    )
