"""Manage saved glossaries and document terms without depending on a view."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from enum import StrEnum
from functools import partial
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, Signal, Slot

from dlx_tray.contracts.ai_models import EXTRACT_TERMS_MAX_UNITS, ExtractTermsResponse
from dlx_tray.core.glossary_terms import ChosenTerms
from dlx_tray.core.models import (
    CloudAuthError,
    CloudQuotaExceededError,
    GlossaryEntry,
    Language,
    TermGlossary,
)
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.base import AiTranslator
from dlx_tray.services.glossary import Glossary, GlossaryFormatError, GlossaryStore
from dlx_tray.ui.operations import Operations, Worker
from dlx_tray.ui.workers import TermExtractionWorker

log = logging.getLogger(__name__)

type GlossarySelection = tuple[Glossary, tuple[GlossaryEntry, ...]]
type TranslationSnapshot = tuple[str | SourceFile, Language, Language]


class Use(StrEnum):
    """What glossaries do for a pair of languages. All after INSERTED_IF_CHOSEN is only a hint."""

    UNUSED = "unused"
    EMPTY = "empty"
    INSERTED = "inserted"
    # With "Auto-detect" there would be only a hint, because several glossaries fit.
    INSERTED_IF_CHOSEN = "inserted_if_chosen"
    SEVERAL = "several"
    TYPING = "typing"
    ANY_LANGUAGE = "any_language"
    UKRAINIAN = "ukrainian"
    UNCHECKED = "unchecked"


def _term_glossaries(selections: Iterable[GlossarySelection]) -> tuple[TermGlossary, ...]:
    return tuple(
        TermGlossary(glossary.source, glossary.target, entries) for glossary, entries in selections
    )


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
    # A new or imported glossary, or one that has got its first terms.
    added = Signal(object)

    def __init__(self, path: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._store = partial(GlossaryStore, path)
        self._task: QThread | None = None
        self.glossaries: tuple[Glossary, ...] = ()
        self.sizes: dict[int, int] = {}
        # What the Glossaries page shows. Another reader of the list must not change it.
        self.selected_id: int | None = None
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
        def read() -> tuple[tuple[Glossary, ...], dict[int, int]]:
            store = self._store()
            return store.list(), store.sizes()

        def update(content: tuple[tuple[Glossary, ...], dict[int, int]]) -> None:
            glossaries, self.sizes = content
            self.glossaries = glossaries
            ids = [glossary.id for glossary in glossaries]
            wanted = self.selected_id if selected_id is None else selected_id
            row = ids.index(wanted) if wanted in ids else 0
            self.listed.emit(row if glossaries else -1)

        self._run(read, update)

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
            self._announce((updated, entries))
            if saved is not None:
                saved()
            else:
                self.refresh(updated.id)

        self._run(lambda: self._store().save(glossary, entries), finished)

    def _announce(self, selection: GlossarySelection) -> None:
        glossary_id, entries = _saved_id(selection[0]), selection[1]
        is_first = not self.sizes.get(glossary_id)
        self.sizes[glossary_id] = len(entries)
        if entries and is_first:
            self.added.emit(selection)

    def delete(self, glossary: Glossary) -> None:
        glossary_id = _saved_id(glossary)

        def deleted(_result: None) -> None:
            self.glossary_changed.emit(glossary_id, None)
            self.refresh()

        self._run(lambda: self._store().delete(glossary_id), deleted)

    def import_file(self, path: Path, glossary: Glossary) -> None:
        def read() -> GlossarySelection:
            store = self._store()
            saved = store.import_file(path, glossary)
            return saved, store.entries(_saved_id(saved))

        def finished(selection: GlossarySelection) -> None:
            self._announce(selection)
            self.refresh(selection[0].id)

        self._run(read, finished)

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
            self._announce((glossary, entries))
            merged()

        self._run(merge, finished)


class GlossaryController(QObject):
    """Hold the glossaries chosen for translation and extract document terms."""

    changed = Signal()
    # The user, a deletion or a restart changed which glossaries are in use.
    choice_changed = Signal()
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
        # The glossaries in use by their id, one for each pair of languages.
        self._chosen: dict[int, GlossarySelection] = {}
        # Remembered glossaries that were not read yet.
        self._unread: tuple[int, ...] = ()
        self._reading: _StoreTask[list[GlossarySelection]] | None = None
        # They do not come back by themselves.
        self._stopped_ids: set[int] = set()
        # New glossaries that wait until the remembered ones are known.
        self._waiting: list[GlossarySelection] = []
        # The switch for all glossaries. It keeps the choice.
        self.paused = False
        self._cloud: AiTranslator | None = None
        self._budget = EXTRACT_TERMS_MAX_UNITS
        self._snapshot: TranslationSnapshot | None = None
        self._response: ExtractTermsResponse | None = None
        operations.cancelled.connect(self._forget_request)
        operations.stopped.connect(self._stopped)

    def set_provider(self, cloud: AiTranslator | None, budget: int) -> None:
        self._cloud = cloud
        self._budget = budget
        self.changed.emit()

    # Chosen glossaries

    @property
    def chosen_ids(self) -> tuple[int, ...]:
        """What to remember, also for glossaries that could not be read this time."""
        return (*self._unread, *self._chosen)

    @property
    def chosen(self) -> tuple[Glossary, ...]:
        return tuple(glossary for glossary, _ in self._chosen.values())

    def set_paused(self, paused: bool) -> None:
        if paused != self.paused:
            self.paused = paused
            self.changed.emit()
            self.choice_changed.emit()

    def is_chosen(self, glossary: Glossary) -> bool:
        return glossary.id in self._chosen

    def chosen_for(self, source: Language, target: Language) -> GlossarySelection | None:
        """The glossary in use for these languages. The exact source language goes first."""
        fitting = [item for item in self._chosen.values() if item[0].supports(source, target)]
        # One without terms leaves its place to another one.
        fitting.sort(key=lambda item: (not item[1], item[0].source is not source))
        return fitting[0] if fitting else None

    def chosen_into(self, target: Language) -> list[Glossary]:
        """The glossaries in use for a target language. Those without terms do nothing."""
        fitting = [item for item in self._chosen.values() if item[0].target == target]
        return [item[0] for item in ([item for item in fitting if item[1]] or fitting[:1])]

    def terms(self, source: Language, target: Language) -> tuple[GlossaryEntry, ...]:
        chosen = None if self.paused else self.chosen_for(source, target)
        return chosen[1] if chosen is not None else ()

    @property
    def term_glossaries(self) -> tuple[TermGlossary, ...]:
        """What the user chose, for a translation outside the AI mode."""
        return () if self.paused else _term_glossaries(self._chosen.values())

    def explain(self, source: Language, target: Language, *, typing: bool) -> Use:
        """What the chosen glossaries do for these languages while nothing is paused."""
        # With "Auto-detect" the text can have the language of any of them.
        fitting = [
            item
            for item in self._chosen.values()
            if item[0].target == target
            and (source is Language.AUTO or item[0].supports(source, target))
        ]
        if not fitting:
            return Use.UNUSED
        fitting = [item for item in fitting if item[1]]
        if not fitting:
            return Use.EMPTY
        chosen = _term_glossaries(self._chosen.values())
        detects = ChosenTerms(chosen, Language.AUTO, target)
        if source is not Language.AUTO:
            if ChosenTerms(chosen, source, target).inserts:
                others = [item for item in chosen if item.target == target and item.entries]
                return Use.INSERTED if len(others) < 2 else Use.INSERTED_IF_CHOSEN
            return Use.UKRAINIAN if source is Language.UK else Use.UNCHECKED
        if len(fitting) > 1:
            return Use.SEVERAL
        language = fitting[0][0].source
        if language is Language.AUTO:
            return Use.ANY_LANGUAGE
        if not detects.inserts:
            return Use.UKRAINIAN if language is Language.UK else Use.UNCHECKED
        # Translation while typing sends one request, so it cannot correct a wrong language.
        return Use.TYPING if typing else Use.INSERTED

    def ends_insertion(self, selection: GlossarySelection) -> str:
        """The name of a glossary whose terms automatic detection would then only hint at."""
        glossary = selection[0]
        others = [
            item
            for item in self._chosen.values()
            if item[1] and item[0].id != glossary.id and item[0].languages != glossary.languages
        ]
        before = ChosenTerms(_term_glossaries(others), Language.AUTO, glossary.target)
        after = ChosenTerms(_term_glossaries([*others, selection]), Language.AUTO, glossary.target)
        if not before.inserts or after.inserts:
            return ""
        return next(item[0].name for item in others if item[0].target == glossary.target)

    def adopt(self, selection: GlossarySelection) -> None:
        """Use a new glossary at once, unless that would replace or weaken another one."""
        if not selection[1] or selection[0].id in self._stopped_ids:
            # Its first terms would change something without a question.
            return
        if self._unread:
            self._waiting.append(selection)
        elif self._chosen_exactly(selection[0]) is None and not self.ends_insertion(selection):
            self.use(selection)

    def _choose(self, selection: GlossarySelection) -> None:
        """Put a glossary in use, instead of another one for the same languages."""
        glossary = selection[0]
        self._chosen = {
            key: item
            for key, item in self._chosen.items()
            if key != glossary.id and item[0].languages != glossary.languages
        }
        self._chosen[_saved_id(glossary)] = selection

    def _forget_unread(self, glossary_id: int) -> bool:
        """What happens now is newer than what a running read will bring."""
        known = glossary_id in self._unread
        self._unread = tuple(item for item in self._unread if item != glossary_id)
        return known

    def use(self, selection: GlossarySelection) -> None:
        self._stopped_ids.discard(_saved_id(selection[0]))
        self._forget_unread(_saved_id(selection[0]))
        self._choose(selection)
        self.changed.emit()
        self.choice_changed.emit()

    def stop_using(self, glossary: Glossary) -> None:
        glossary_id = _saved_id(glossary)
        self._stopped_ids.add(glossary_id)
        unread = self._forget_unread(glossary_id)
        if self._chosen.pop(glossary_id, None) is not None or unread:
            self.changed.emit()
            self.choice_changed.emit()

    @Slot(int, object)
    def update_saved(self, glossary_id: int, selection: GlossarySelection | None) -> None:
        """Keep the chosen glossaries in step with a change in the library."""
        if glossary_id not in self.chosen_ids:
            return
        if selection is None:
            self._chosen.pop(glossary_id, None)
            self._forget_unread(glossary_id)
            self.changed.emit()
            self.choice_changed.emit()
        else:
            # New languages can meet those of another chosen glossary.
            self.use(selection)

    def restore(self, ids: Sequence[int], *, paused: bool = False) -> None:
        """Read the remembered glossaries in the background. Deleted ones are forgotten."""
        # This is no choice of the user, so nothing has to be saved.
        self.paused = paused
        self.changed.emit()
        path = self.path
        if not ids or path is None or self._reading is not None:
            return
        self._unread = tuple(ids)

        def read() -> list[GlossarySelection]:
            store = GlossaryStore(path)
            saved = {glossary.id: glossary for glossary in store.list()}
            found = []
            for glossary_id in ids:
                # One that is deleted right now must not take the others with it.
                with suppress(GlossaryFormatError):
                    if glossary_id in saved:
                        found.append((saved[glossary_id], store.entries(glossary_id)))
            return found

        self._reading = task = _StoreTask(self, read)
        task.finished.connect(self._restored, Qt.ConnectionType.QueuedConnection)
        task.start()

    @Slot()
    def _restored(self) -> None:
        task, self._reading = self._reading, None
        if task is None:
            return
        task.wait()
        task.setParent(None)
        task.deleteLater()
        if task.result is None:
            # The next start tries again. Until then a new glossary would replace unknown ones.
            self._waiting = []
            return
        remembered = self.chosen_ids
        waiting, self._unread = self._unread, ()
        newer, self._chosen = self._chosen, {}
        # A later choice is behind an earlier one, and the choices of this session come last.
        for selection in (*task.result[0], *newer.values()):
            glossary = selection[0]
            if glossary.id in waiting or glossary.id in newer:
                self._choose(selection)
        self.changed.emit()
        if self.chosen_ids != remembered:
            self.choice_changed.emit()
        added, self._waiting = self._waiting, []
        for selection in added:
            self.adopt(selection)

    def _chosen_exactly(self, glossary: Glossary) -> GlossarySelection | None:
        return self.chosen_pair(*glossary.languages)

    def chosen_pair(self, source: Language, target: Language) -> GlossarySelection | None:
        """The glossary in use for exactly these languages, also without terms."""
        return next(
            (item for item in self._chosen.values() if item[0].languages == (source, target)),
            None,
        )

    def replaced_by(self, glossary: Glossary) -> str:
        """The name of the glossary that is in use for the languages of this one."""
        other = self._chosen_exactly(glossary)
        return other[0].name if other is not None and other[0].id != glossary.id else ""

    def wait(self) -> None:
        if self._reading is not None:
            self._reading.wait()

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
            message = self.tr("Google rejected the Gemini key. Check it in Settings.")
        elif issubclass(error, CloudQuotaExceededError):
            message = self.tr("The Gemini key cannot be used now. Its limit is reached.")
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
