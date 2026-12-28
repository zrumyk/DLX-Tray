"""Run translations and hold their state without depending on a view."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Literal

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QTextCursor, QTextDocument

from dlx_tray.core import chunker
from dlx_tray.core.diagnostics import DiagnosticProvider
from dlx_tray.core.models import (
    Formality,
    FreeLimitPause,
    Language,
    LocalCooldownError,
    MissingTerm,
    RateLimitedError,
    RequestReport,
    TermGlossary,
    TranslationAnnotations,
    TranslationError,
    TranslationOptions,
    TranslationResult,
)
from dlx_tray.core.pipeline import FailureAction, JobResult, TranslationJob
from dlx_tray.core.retry import whole_seconds
from dlx_tray.core.second_language import is_already_in
from dlx_tray.fileio.translation import SourceFile
from dlx_tray.providers.deepl_official import PROVIDER_NAME as DEEPL_NAME
from dlx_tray.providers.deeplx import PROVIDER_NAME as DLX_NAME
from dlx_tray.services.history import HistoryEntry, HistoryStore, Translation
from dlx_tray.ui.ai_cost import JobCost
from dlx_tray.ui.operations import Operations, Worker
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.text_loader import TextLoader
from dlx_tray.ui.workers import FileJobResult, TranslationWorker

# The pages that translate. The others leave the last one of them as it is.
type WorkPage = Literal["text", "files", "images"]
# Gives the job for the options, and for AI or not.
type JobSelector = Callable[[TranslationOptions, bool], TranslationJob | None]

# Splitting this much ordinary text takes a few milliseconds. Many tiny paragraphs take longer.
_IMMEDIATE_COUNT_CHARS = 10_000
_COUNT_DELAY_MS = 200


def document_text(document: QTextDocument) -> str:
    # QTextDocument.toPlainText() turns non-breaking spaces into ordinary spaces.
    return document.toRawText().replace("\u2029", "\n")


def as_on_page(text: str) -> str:
    """The text as the Text page would give it back, for example with its line ends."""
    document = QTextDocument()
    document.setPlainText(text)
    return document_text(document)


@dataclass(frozen=True, slots=True)
class ChunkFailure:
    number: int
    total: int
    error: TranslationError
    page: WorkPage
    count: int
    # All requests with AI of the job. Several parts run at once, so none belongs to one part.
    cost: JobCost | None = None

    @property
    def in_file(self) -> bool:
        return self.page == "files"


@dataclass(frozen=True, slots=True)
class MadeWith:
    """The glossaries that were in use for a translation."""

    glossaries: tuple[TermGlossary, ...]
    # Translation while typing puts no terms into a text whose language it has to detect.
    typing: bool = False
    # Whether DLX alone has translated. The DeepL API gets no terms, only the hint is for it.
    inserted: bool = True

    @classmethod
    def by(cls, result: JobResult, glossaries: tuple[TermGlossary, ...]) -> MadeWith:
        return cls(glossaries, inserted=not set(result.chunk_providers) - {DLX_NAME, None})

    def sent(self, source: Language) -> tuple[TermGlossary, ...]:
        if not self.inserted or (self.typing and source is Language.AUTO):
            return ()
        return self.glossaries


@dataclass(frozen=True, slots=True)
class _Sheet:
    """What one service has shown for a text, while the user looks at the other one."""

    source: str
    languages: tuple[Language, Language]
    text: str
    # Nothing for a part of a translation.
    translation: Translation | None
    missing_terms: tuple[MissingTerm, ...]
    hinted: tuple[TermGlossary, ...]
    made_with: MadeWith | None
    cost: JobCost | None
    options: TranslationOptions | None
    # Whether a part of the source has no translation.
    is_partly: bool
    detected: Language | None
    is_already_in: bool


class TranslationController(QObject):
    # Whether actions are available: connection, languages, detected source or input changed.
    state_changed = Signal()
    languages_changed = Signal()
    # How many images of the file are read, of how many.
    pictures_read = Signal(int, int)
    # A whole document was replaced, so its view should return to the start.
    text_replaced = Signal(object)
    counter_changed = Signal()
    # Provider, retry countdown, rate limit or key offer changed.
    status_changed = Signal()
    message_changed = Signal(str)
    settings_requested = Signal()
    # A new translation replaces the previous result.
    started = Signal()
    # The other service shows its own sheet for the text.
    sheet_changed = Signal()
    file_finished = Signal(object)
    # A request to AI began or ended.
    cost_changed = Signal()
    # Where a new part of the translation begins in the result.
    result_added = Signal(int)
    # Annotations, the source and result they describe, and whether they come from history.
    annotated = Signal(object, str, str, bool)
    failure_raised = Signal(object)
    failure_withdrawn = Signal()

    def __init__(
        self,
        operations: Operations,
        source_document: QTextDocument,
        result_document: QTextDocument,
        parent: QObject | None = None,
        *,
        source: Language = Language.AUTO,
        target: Language = Language.UK,
        chunk_size: int = chunker.DEFAULT_MAX_UNITS,
        job: TranslationJob | None = None,
        formality: Formality = Formality.DEFAULT,
        unavailable_reason: str | None = None,
        loader: TextLoader | None = None,
    ) -> None:
        super().__init__(parent)
        # Without a loader the view must be able to lay out a long text at once.
        self._loader = loader
        if loader is not None:
            loader.changed.connect(self.state_changed)
        self.operations = operations
        self.source_document = source_document
        self.result_document = result_document
        self._text_document = source_document
        self.source_language = source
        self.target_language = target
        self.detected_source: Language | None = None
        # The languages and the detected language of the documents shown before.
        self._detected: dict[QTextDocument, tuple[tuple[Language, Language], Language | None]] = {}
        # The translation next to each source. An edit removes its entry.
        self._translated: dict[QTextDocument, Translation] = {}
        self._missing_terms: dict[QTextDocument, tuple[MissingTerm, ...]] = {}
        # The glossaries that these terms come from.
        self._hinted: dict[QTextDocument, tuple[TermGlossary, ...]] = {}
        # How the shown translation got its terms, or None if nobody knows.
        self._made_with: dict[QTextDocument, MadeWith | None] = {}
        self._running_glossaries: tuple[TermGlossary, ...] | None = None
        self.source_file: SourceFile | None = None
        self.page: WorkPage = "text"
        # The pages whose translations go to Gemini.
        self.ai_pages: frozenset[WorkPage] = frozenset()
        self.job = job
        self._select_job: JobSelector | None = None
        self._chunk_size = job.chunk_budget if job else chunk_size
        self._formality = formality
        self.unavailable_reason = unavailable_reason
        self.connection_status = ""
        # Every status that DLX had. A running translation must not keep an old one.
        self._dlx_status = ""
        self._dlx_statuses: set[str] = set()
        self.requires_settings = False
        self.key_unreadable = False
        self._can_add_api_key = False
        # DLX has reached its limit, so a key for another service would help.
        self._key_helps = False
        # What a running translation started with. Another page can have another service.
        self._running_status = ""
        self._open_history: Callable[[], HistoryStore] | None = None
        # Whether the images of a file are translated too.
        self.translates_pictures = False
        self._counter_text = ""
        self._pieces = 0
        # The length of every paragraph of the text.
        self.lengths: tuple[int, ...] = ()
        # What the running translation with AI, or the last one, has cost.
        self.job_cost: JobCost | None = None
        # The page that the running translation belongs to.
        self.running_page: WorkPage = "text"
        self._costs: dict[QTextDocument, JobCost | None] = {}
        # Sources whose translation lacks a part, which is no reason to hide what it cost.
        self._partly: dict[QTextDocument, tuple[Language, Language]] = {}
        # The choices for AI behind each translation.
        self._chosen: dict[QTextDocument, TranslationOptions | None] = {}
        # Whether the source of each translation was in the target language already.
        self._already_in: dict[QTextDocument, bool] = {}
        self.running_options: TranslationOptions | None = None
        # The sheets of the Text page for AI and for the standard translation.
        self._sheets: dict[bool, _Sheet] = {}
        self._count_timer = QTimer(self)
        self._count_timer.setSingleShot(True)
        self._count_timer.setInterval(_COUNT_DELAY_MS)
        self._count_timer.timeout.connect(self.update_counter)
        self.provider: str | None = None
        # The page with the translation of this provider, because each page chooses its own.
        self._provider_page: WorkPage = "text"
        self.rate_limited = False
        self.retry_text = ""
        self._retry_waits: dict[int, tuple[float, type[TranslationError]]] = {}
        self._retry_timer = QTimer(self)
        self._retry_timer.setInterval(100)
        self._retry_timer.timeout.connect(self._update_retry)
        self._rendered_chars = 0
        self._failure_pending = False
        source_document.contentsChanged.connect(self._source_edited)
        operations.busy_changed.connect(self.state_changed)
        operations.cancelled.connect(self._cancelled)
        operations.stopped.connect(self._stopped)
        self.update_counter()

    # Input

    def show_file(
        self,
        source: SourceFile | None,
        source_document: QTextDocument,
        result_document: QTextDocument,
    ) -> None:
        """Switch between the text documents and the empty ones that stand for a file."""
        self.source_document.contentsChanged.disconnect(self._source_edited)
        self._detected[self.source_document] = self.languages, self.detected_source
        self.source_file = source
        self.source_document = source_document
        self.result_document = result_document
        source_document.contentsChanged.connect(self._source_edited)
        # A detected language belongs to its text and to the languages of that translation.
        languages, detected = self._detected.get(source_document, (None, None))
        self.detected_source = detected if languages == self.languages else None
        self.update_counter()

    @Slot()
    def _source_edited(self) -> None:
        # The language can be detected before the loader has put in the rest of a long text.
        if not self.is_loading:
            self._partly.pop(self.source_document, None)
            self.detected_source = None
            self._translated.pop(self.source_document, None)
        # Count a short text at once and a long one after a pause in editing.
        if self.source_document.characterCount() <= _IMMEDIATE_COUNT_CHARS:
            self.update_counter()
        else:
            self._count_timer.start()
            self.state_changed.emit()

    @qt_property(bool, notify=state_changed)
    def is_current(self) -> bool:
        """Whether the result translates the present source with the chosen languages."""
        return self._current(self.source_document) is not None

    @qt_property(bool, notify=state_changed)
    def is_already_in_target(self) -> bool:
        """Whether the present text of the Text page needed no translation."""
        document = self._text_document
        return self._current(document) is not None and self._already_in.get(document, False)

    @property
    def already_text(self) -> str:
        return self.tr("The text is already in the target language.")

    @property
    def outcome_text(self) -> str:
        """What the status says about a finished translation of the Text page."""
        if self.is_already_in_target:
            return self.already_text
        return self.tr("Translation complete.")

    @property
    def savable(self) -> Translation | None:
        """The shown translation of a text, unless the text had nothing to translate."""
        shown = None if self.in_file else self._current(self.source_document)
        return shown if shown is not None and shown.provider else None

    def _current(self, document: QTextDocument) -> Translation | None:
        shown = self._translated.get(document)
        if shown is None or (shown.source_lang, shown.target_lang) != self.languages:
            return None
        return shown

    def missing_terms(self, document: QTextDocument) -> tuple[MissingTerm, ...]:
        """Glossary terms that the present translation of a source does not have."""
        if self._current(document) is None:
            return ()
        return self._missing_terms.get(document, ())

    def set_missing_terms(
        self,
        document: QTextDocument,
        terms: tuple[MissingTerm, ...],
        glossaries: tuple[TermGlossary, ...],
    ) -> None:
        """Take the terms of other glossaries for the same translation."""
        self._missing_terms[document] = terms
        self._hinted[document] = glossaries
        self.state_changed.emit()

    def hinted_glossaries(self, document: QTextDocument) -> tuple[TermGlossary, ...]:
        return self._hinted.get(document, ())

    def made_with(self, document: QTextDocument) -> MadeWith | None:
        """The glossaries behind the present translation of a source, if they are known."""
        return self._made_with.get(document) if self._current(document) is not None else None

    def cost_of(self, document: QTextDocument) -> JobCost | None:
        """What the present translation of a source has cost, if this session knows it."""
        shown = self._is_partly(document) or self._current(document) is not None
        return self._costs.get(document) if shown else None

    def _is_partly(self, document: QTextDocument) -> bool:
        """Whether a part of the present source is translated into the chosen language."""
        return self._partly.get(document) == self.languages

    def options_of(self, document: QTextDocument) -> TranslationOptions | None:
        """The choices for AI behind the present translation of a source."""
        return self._chosen.get(document) if self._current(document) is not None else None

    def detected_for(self, document: QTextDocument) -> Language | None:
        if document is self.source_document:
            return self.detected_source
        languages, detected = self._detected.get(document, (None, None))
        return detected if languages == self.languages else None

    def present(self, document: QTextDocument) -> Translation | None:
        """The present translation of a source."""
        return self._current(document)

    @property
    def has_source(self) -> bool:
        # A long text waiting to be counted is treated as translatable until then.
        return self.source_file is not None or self._pieces > 0 or self._count_timer.isActive()

    @qt_property(bool, notify=state_changed)
    def is_loading(self) -> bool:
        """Whether a long text is still being put into a document."""
        return self._loader is not None and self._loader.is_active

    @qt_property(str, notify=state_changed)
    def unavailable_text(self) -> str:
        return self.unavailable_reason or ""

    @qt_property(bool, notify=state_changed)
    def in_file(self) -> bool:
        """Whether the current documents show a file."""
        return self.source_file is not None

    @qt_property(bool, notify=state_changed)
    def shows_text(self) -> bool:
        """Whether the current documents are those of the Text page."""
        return self.source_document is self._text_document

    @qt_property(bool, notify=state_changed)
    def can_start(self) -> bool:
        """Whether a translation could start if there were a text."""
        return (
            (self.unavailable_reason is None or self.requires_settings)
            and not self.operations.is_busy
            and not self.is_loading
        )

    def can_start_with(self, *, ai: bool) -> bool:
        """The same for a page that is not open. The connection belongs to the open one."""
        if ai == self.ai_mode:
            return self.can_start
        return not self.operations.is_busy and not self.is_loading

    @qt_property(bool, notify=state_changed)
    def can_translate(self) -> bool:
        return self.can_start and self.has_source

    @Slot()
    def update_counter(self) -> None:
        self._count_timer.stop()
        if self.source_file is not None:
            self._counter_text = self.tr("File translation")
        else:
            self._count_text(document_text(self.source_document))
        self.counter_changed.emit()
        self.state_changed.emit()

    @qt_property(str, notify=counter_changed)
    def counter_text(self) -> str:
        return self._counter_text

    def _count_text(self, text: str) -> None:
        official = self.job is not None and self.job.translator.name == DEEPL_NAME
        paragraphs = chunker.paragraphs(text)
        if self.ai_mode or official:
            self._pieces = sum(bool(segment.text.strip()) for segment in paragraphs)
            self.lengths = tuple(
                chunker.utf16_len(segment.text) for segment in paragraphs if segment.text.strip()
            )
        else:
            self._pieces = sum(
                chunk.translatable
                for paragraph in paragraphs
                for chunk in chunker.split_segment(paragraph.text, self._chunk_size)
            )
        chars = chunker.utf16_len(text)
        self._counter_text = self.tr("Characters: {chars}").format(chars=chars)

    # Languages

    @qt_property(str, notify=languages_changed)
    def source_code(self) -> str:
        return self.source_language.value

    @qt_property(str, notify=languages_changed)
    def target_code(self) -> str:
        return self.target_language.value

    @qt_property(str, notify=state_changed)
    def detected_code(self) -> str:
        return self.detected_source.value if self.detected_source is not None else ""

    @qt_property(bool, notify=state_changed)
    def can_choose_languages(self) -> bool:
        return not self.operations.is_busy

    @Slot(str)
    def choose_source(self, code: str) -> None:
        self.set_source_language(Language(code))
        self.languages_changed.emit()

    @Slot(str)
    def choose_target(self, code: str) -> None:
        self.set_target_language(Language(code))
        self.languages_changed.emit()

    @property
    def languages(self) -> tuple[Language, Language]:
        return self.source_language, self.target_language

    def set_source_language(self, language: Language) -> None:
        if language != self.source_language:
            self.source_language = language
            self._clear_detected()

    @property
    def gives_terms(self) -> bool:
        """Whether the chosen service gets glossary terms. The DeepL API does not."""
        return self.job is None or self.job.translator.name != DEEPL_NAME

    def set_target_language(self, language: Language) -> None:
        if language != self.target_language:
            self.target_language = language
            self._clear_detected()

    @qt_property(bool, notify=state_changed)
    def knows_source_language(self) -> bool:
        return self.source_language != Language.AUTO or self.detected_source is not None

    @qt_property(bool, notify=state_changed)
    def can_swap(self) -> bool:
        return (
            self.knows_source_language
            and not self.operations.is_busy
            and not self.is_loading
            and self.source_file is None
        )

    def forget_detected(self, document: QTextDocument) -> None:
        """Another file has another language. The other page keeps its own."""
        self._detected.pop(document, None)
        if document is self.source_document:
            self._clear_detected()
            self.clear_status()

    def _clear_detected(self) -> None:
        self.detected_source = None
        self.state_changed.emit()

    @Slot()
    def swap(self) -> None:
        swapped = self._current(self.source_document)
        source = self.source_language
        if source == Language.AUTO:
            if self.detected_source is None:
                return
            source = self.detected_source
        self.source_language = Language(self.target_language.partition("-")[0])
        self.target_language = source
        # Views read the languages when the state changes, so they need the new ones first.
        self.languages_changed.emit()
        self._clear_detected()
        if not self.result_document.isEmpty():
            source_text = document_text(self.source_document)
            result_text = document_text(self.result_document)
            self.replace_text(self.source_document, result_text)
            self.replace_text(self.result_document, source_text)
            if swapped is not None:
                self._mark_current(result_text, source_text, swapped.provider)

    def replace_text(self, document: QTextDocument, text: str) -> None:
        if self._loader is None:
            document.setPlainText(text)
        else:
            self._loader.replace(document, text)
        self.text_replaced.emit(document)

    def _mark_current(
        self,
        source_text: str,
        target_text: str,
        provider: str,
        annotations: TranslationAnnotations | None = None,
        document: QTextDocument | None = None,
        missing_terms: tuple[MissingTerm, ...] = (),
        made_with: MadeWith | None = None,
        cost: JobCost | None = None,
        options: TranslationOptions | None = None,
        detected: Language | None = None,
        translated_from: frozenset[Language] = frozenset(),
    ) -> None:
        source, target = self.languages
        document = self.source_document if document is None else document
        self._missing_terms[document] = missing_terms
        self._made_with[document] = made_with
        self._partly.pop(document, None)
        self._costs[document] = cost
        self._chosen[document] = options
        if source is not Language.AUTO:
            # The user has named the language of the text.
            detected = source
        # A text without words went to no service.
        self._already_in[document] = bool(provider) and is_already_in(
            target, source_text, target_text, detected, translated_from
        )
        self._hinted[document] = made_with.glossaries if made_with is not None else ()
        self._translated[document] = Translation(
            source_lang=source,
            target_lang=target,
            source_text=source_text,
            target_text=target_text,
            provider=provider,
            annotations=annotations,
        )
        self.state_changed.emit()

    def show_automatic(
        self,
        source_document: QTextDocument,
        result_document: QTextDocument,
        result: TranslationResult,
        missing_terms: tuple[MissingTerm, ...] = (),
        glossaries: tuple[TermGlossary, ...] = (),
    ) -> None:
        """Show a translation that nobody asked for with the button.

        The text page can be hidden behind a file meanwhile.
        """
        # The view keeps its place, because this happens again and again while the user types.
        result_document.setPlainText(result.text)
        self._mark_current(
            document_text(source_document),
            result.text,
            result.provider,
            document=source_document,
            missing_terms=missing_terms,
            made_with=MadeWith(glossaries, typing=True),
            detected=result.detected_source,
            translated_from=result.translated_from,
        )
        detected = result.detected_source
        if self.source_language != Language.AUTO or detected is None or not detected.can_be_target:
            detected = None
        if source_document is self.source_document:
            self.detected_source = detected
            self.clear_status()
            self._name_provider(result.provider, "text")
            self.state_changed.emit()
        else:
            self._detected[source_document] = self.languages, detected

    def show_entry(self, entry: HistoryEntry, *, saved: bool = False) -> None:
        """Put a saved translation into the text documents."""
        self.source_language = (
            entry.source_lang if entry.source_lang.can_be_source else Language.AUTO
        )
        if entry.target_lang.can_be_target:
            self.target_language = entry.target_lang
        self.languages_changed.emit()
        self._clear_detected()
        self.replace_text(self.source_document, entry.source_text)
        self.replace_text(self.result_document, entry.target_text)
        self._mark_current(entry.source_text, entry.target_text, entry.provider, entry.annotations)
        if entry.annotations is not None:
            self.annotated.emit(entry.annotations, entry.source_text, entry.target_text, True)
        self.clear_status()
        self.message_changed.emit(
            self.tr("Opened saved translation.")
            if saved
            else self.tr("Opened translation from history.")
        )

    # Provider configuration

    @property
    def ai_mode(self) -> bool:
        """Whether the page of now translates with AI."""
        return self.page in self.ai_pages

    def _show_sheet(self, *, of_ai: bool) -> None:
        """Keep the shown translation of the text, and bring back the one of the other service."""
        source, result = self.source_document, self.result_document
        text = document_text(source)
        self._sheets.pop(not of_ai, None)
        # The translation of an earlier text or language would come back as one of this text.
        if self._current(source) is not None or self._is_partly(source):
            self._sheets[not of_ai] = _Sheet(
                text,
                self.languages,
                document_text(result),
                self._current(source),
                self._missing_terms.get(source, ()),
                self._hinted.get(source, ()),
                self._made_with.get(source),
                self._costs.get(source),
                self._chosen.get(source),
                self._is_partly(source),
                self.detected_source,
                self._already_in.get(source, False),
            )
        self.sheet_changed.emit()
        kept = self._sheets.pop(of_ai, None)
        self._translated.pop(source, None)
        self._partly.pop(source, None)
        if kept is None or (kept.source, kept.languages) != (text, self.languages):
            self.replace_text(result, "")
            self._clear_detected()
            return
        self.replace_text(result, kept.text)
        if kept.translation is not None:
            self._translated[source] = kept.translation
        self._missing_terms[source], self._hinted[source] = kept.missing_terms, kept.hinted
        self._made_with[source], self._costs[source] = kept.made_with, kept.cost
        self._chosen[source], self._already_in[source] = kept.options, kept.is_already_in
        if kept.is_partly:
            self._partly[source] = self.languages
        self.detected_source = kept.detected
        self.state_changed.emit()
        shown = kept.translation
        if shown is not None and shown.annotations is not None:
            self.annotated.emit(shown.annotations, shown.source_text, shown.target_text, False)

    def set_ai(self, page: WorkPage, enabled: bool) -> None:
        if page == "text" and self.shows_text and enabled != (page in self.ai_pages):
            self._show_sheet(of_ai=enabled)
        others = self.ai_pages - {page}
        self.ai_pages = others | frozenset[WorkPage]((page,)) if enabled else others
        self.clear_status()

    def set_history(self, path: Path, *, enabled: bool, limit: int) -> None:
        self._open_history = partial(HistoryStore, path, limit) if enabled else None

    def set_connection(
        self,
        status: str,
        job: TranslationJob | None = None,
        *,
        chunk_size: int | None = None,
        formality: Formality | None = None,
        requires_settings: bool = False,
        key_unreadable: bool = False,
        can_add_api_key: bool = False,
        select_job: JobSelector | None = None,
    ) -> None:
        """Record the startup outcome and enable translation when a job is available."""
        self.job = job
        self._select_job = select_job
        self.requires_settings = requires_settings
        self.key_unreadable = key_unreadable
        self._can_add_api_key = can_add_api_key
        self.unavailable_reason = status if job is None else None
        self.connection_status = status
        if job is not None:
            self._chunk_size = job.chunk_budget
        elif chunk_size is not None:
            self._chunk_size = chunk_size
        if formality is not None:
            self._formality = formality
        # The limit of DLX says nothing on a page with AI.
        self._update_retry()
        self.update_counter()

    # Status

    def set_dlx_status(self, status: str) -> None:
        self._dlx_statuses.add(status)
        self._dlx_status = status
        self.status_changed.emit()

    @property
    def shown_status(self) -> str:
        """The service of the running translation, or else the one of the page."""
        if self._running_status in self._dlx_statuses:
            return self._dlx_status
        return self._running_status or self.connection_status

    @property
    def key_offered(self) -> bool:
        return self._key_helps and self._can_add_api_key

    @property
    def provider_text(self) -> str:
        if self.provider is None or self._provider_page != self.page:
            return ""
        names = {DLX_NAME: "DLX", DEEPL_NAME: self.tr("DeepL API"), "cloud_ai": "Gemini"}
        return self.tr("Provider: {name}").format(name=names.get(self.provider, self.provider))

    @property
    def diagnostic_provider(self) -> DiagnosticProvider | None:
        if self.provider == DLX_NAME:
            return DLX_NAME
        if self.provider == DEEPL_NAME:
            return DEEPL_NAME
        return "cloud_ai" if self.provider == "cloud_ai" else None

    def clear_status(self) -> None:
        self.provider = None
        self.rate_limited = self._key_helps = False
        self._retry_waits.clear()
        self._update_retry()

    @Slot(str)
    def _show_provider(self, provider: str) -> None:
        self._name_provider(provider, self.running_page)

    def _name_provider(self, provider: str, page: WorkPage) -> None:
        self.provider, self._provider_page = provider, page
        self.status_changed.emit()

    @Slot()
    def _show_rate_limit(self) -> None:
        if self.operations.can_cancel:
            self.rate_limited = True
            self._update_retry()

    @Slot(object, float, object)
    def _start_retry_wait(
        self, caller: int, deadline: float, error_type: type[TranslationError]
    ) -> None:
        if self.operations.can_cancel:
            self._retry_waits[caller] = (deadline, error_type)
            self._update_retry()

    @Slot(object)
    def _finish_retry_wait(self, caller: int) -> None:
        self._retry_waits.pop(caller, None)
        self._update_retry()

    @property
    def waits_to_retry(self) -> bool:
        return bool(self._retry_waits)

    @property
    def asks(self) -> bool:
        """Whether the running translation waits for an answer of the user."""
        return self._failure_pending

    @property
    def retry_wait(self) -> tuple[float, type[TranslationError]] | None:
        """When the next request that waits goes on, and why it waits."""
        return min(self._retry_waits.values(), key=lambda wait: wait[0], default=None)

    @Slot()
    def _update_retry(self) -> None:
        now = monotonic()
        self._retry_waits = {
            caller: wait for caller, wait in self._retry_waits.items() if wait[0] > now
        }
        if self._retry_waits:
            # Show the next retry when two request threads are waiting.
            deadline, error_type = min(self._retry_waits.values(), key=lambda wait: wait[0])
            if issubclass(error_type, LocalCooldownError):
                warning = self.tr("Tray cooldown. Retrying in {seconds} s.")
            elif issubclass(error_type, FreeLimitPause):
                warning = self.tr("The free Gemini key goes on in {seconds} s.")
            elif issubclass(error_type, RateLimitedError):
                warning = self.tr("Rate limited. Retrying in {seconds} s.")
            else:
                warning = self.tr("Retrying in {seconds} s.")
            self.retry_text = warning.format(seconds=whole_seconds(deadline - now))
            if not self._retry_timer.isActive():
                self._retry_timer.start()
        else:
            self._retry_timer.stop()
            limited = self.rate_limited and not self.ai_mode
            self.retry_text = self.tr("DLX rate limit reached.") if limited else ""
        self.status_changed.emit()

    @Slot()
    def open_key_settings(self) -> None:
        self._key_helps = False
        self.status_changed.emit()
        self.settings_requested.emit()

    # Translation

    def translate(
        self,
        content: str | SourceFile,
        source: Language,
        target: Language,
        options: TranslationOptions,
    ) -> None:
        if self.operations.is_busy or self.is_loading:
            return
        if self._count_timer.isActive():
            self.update_counter()
        worker = self._make_worker(content, source, target, options, ai=self.ai_mode)
        if worker is None:
            return
        worker.progress.connect(self._show_progress)
        worker.pictures_read.connect(self._show_reading)
        worker.finished.connect(self._show_finished)
        self.running_page = "files" if self.source_file is not None else "text"
        self._running_glossaries = None if self.ai_mode else options.term_glossaries
        self.running_options = options if self.ai_mode else None
        self.started.emit()
        self._translated.pop(self.source_document, None)
        self._partly.pop(self.source_document, None)
        self._rendered_chars = 0
        self._clear_detected()
        self.result_document.clear()
        self.message_changed.emit("")
        self.clear_status()
        self._running_status = self.connection_status
        in_file = self.source_file is not None
        self.operations.start(
            worker,
            self.tr("Preparing file translation…") if in_file else self.tr("Starting translation…"),
            maximum=0 if in_file else self._pieces,
            cancellable=True,
        )

    def _make_worker(
        self,
        content: str | SourceFile,
        source: Language,
        target: Language,
        options: TranslationOptions,
        *,
        ai: bool,
    ) -> TranslationWorker | None:
        """Prepare a translation whose problems and waits appear like those of every other one."""
        worker = self._create_worker(content, source, target, options, ai=ai)
        if worker is None:
            return None
        worker.provider_changed.connect(self._show_provider)
        worker.chunk_failed.connect(self._raise_failure)
        worker.failed.connect(self._show_failure)
        return worker

    def make_quiet_worker(
        self,
        content: SourceFile,
        languages: tuple[Language, Language],
        options: TranslationOptions,
        *,
        ai: bool,
        status: str,
    ) -> TranslationWorker | None:
        """Prepare a file of a list. The caller answers its failures.

        ``status`` names the service, because another page can be open by then.
        """
        worker = self._create_worker(content, *languages, options, ai=ai)
        if worker is not None:
            self.clear_status()
            self._running_status = status
            self.running_page = "files"
            worker.provider_changed.connect(self._show_provider)
        return worker

    def _create_worker(
        self,
        content: str | SourceFile,
        source: Language,
        target: Language,
        options: TranslationOptions,
        *,
        ai: bool,
    ) -> TranslationWorker | None:
        if self._select_job is not None:
            job = self._select_job(options, ai)
        else:
            job = self.job
            if job is not None and (ai or options.term_glossaries):
                job = replace(job, default_options=options)
        if job is None:
            return None
        self.job_cost = cost = JobCost() if ai else None
        worker = TranslationWorker(
            job,
            content,
            source,
            target,
            self._formality,
            self._open_history,
            reads_pictures=self.translates_pictures,
        )
        if cost is not None:
            worker.cost = cost
            worker.request_reported.connect(self._count_request)
        worker.dlx_rate_limited.connect(self._show_rate_limit)
        worker.retry_wait_started.connect(self._start_retry_wait)
        worker.retry_wait_finished.connect(self._finish_retry_wait)
        worker.history_saving.connect(self._show_history_saving)
        worker.history_save_failed.connect(self._show_history_save_failure)
        return worker

    def translate_apart(
        self,
        text: str,
        source: Language,
        target: Language,
        options: TranslationOptions,
        finished: Callable[[JobResult], None],
        *,
        ai: bool = False,
        status: str = "",
    ) -> TranslationWorker | None:
        """Translate the text of an image. The documents of the Text page stay.

        ``finished`` is a slot of a QObject in the thread of the interface. ``status`` names the
        service, because another page can be open by then.
        """
        if not self.can_start_with(ai=ai):
            return None
        worker = self._make_worker(text, source, target, options, ai=ai)
        if worker is None:
            return None
        self.running_page = "images"
        self.running_options = options if ai else None
        worker.progress.connect(self._show_progress_apart)
        # An answer from the cache can come before the start returns.
        worker.finished.connect(finished)
        # The label names the provider of a text or a file, whose translation stays.
        worker.provider_changed.disconnect(self._show_provider)
        provider = self.provider
        self.message_changed.emit("")
        self.clear_status()
        self.provider = provider
        self._running_status = status or self.connection_status
        self.status_changed.emit()
        self.operations.start(worker, self.tr("Starting translation…"), cancellable=True)
        return worker

    def show_translation(
        self,
        shown: Translation,
        result: JobResult,
        glossaries: tuple[TermGlossary, ...],
        cost: JobCost | None = None,
        options: TranslationOptions | None = None,
    ) -> None:
        """Put a finished translation of another page or the popup into the text documents."""
        self.source_language, self.target_language = shown.source_lang, shown.target_lang
        self.languages_changed.emit()
        self._clear_detected()
        if self._loader is not None:
            self._loader.cancel(self.source_document)
        cursor = QTextCursor(self.source_document)
        cursor.select(QTextCursor.SelectionType.Document)
        # Undo brings back the text that was there.
        if self._loader is not None:
            self._loader.insert(cursor, shown.source_text)
        else:
            cursor.insertText(shown.source_text)
        self.text_replaced.emit(self.source_document)
        self.replace_text(self.result_document, shown.target_text)
        self.clear_status()
        if shown.provider:
            self._name_provider(shown.provider, "text")
        detected = result.detected_source
        if shown.source_lang == Language.AUTO and detected is not None and detected.can_be_target:
            self.detected_source = detected
        # A skipped part is still in the source language.
        if None not in result.chunk_providers:
            self._mark_current(
                shown.source_text,
                shown.target_text,
                shown.provider,
                result.annotations,
                missing_terms=result.missing_terms,
                # The terms of AI are among its choices.
                made_with=MadeWith.by(result, glossaries) if options is None else None,
                cost=cost,
                options=options,
                detected=result.detected_source,
                translated_from=result.translated_from,
            )
        elif cost is not None:
            self._partly[self.source_document] = self.languages
            self._costs[self.source_document] = cost
        if result.annotations is not None:
            self.annotated.emit(result.annotations, shown.source_text, shown.target_text, False)
        self.state_changed.emit()
        self.message_changed.emit(self.outcome_text)

    @Slot(int, int, str)
    def _show_progress_apart(self, processed: int, total: int, _text: str) -> None:
        self.operations.report(processed, total, self._progress_text(processed, total))

    def _progress_text(self, processed: int, total: int) -> str:
        text = self.tr("Paragraphs completed {processed} of {total}")
        return text.format(processed=processed, total=total)

    @Slot(int, int)
    def _show_reading(self, number: int, total: int) -> None:
        text = self.tr("Reading images: {number} of {total}").format(number=number, total=total)
        self.operations.report(number, total, text)
        self.pictures_read.emit(number, total)

    @Slot(int, int, str)
    def _show_progress(self, processed: int, total: int, text: str) -> None:
        label = (
            self.tr("File translation · Segments completed {processed} of {total}").format(
                processed=processed, total=total
            )
            if self.source_file is not None
            else self._progress_text(processed, total)
        )
        self.operations.report(processed, total, label)
        if self.source_file is None:
            self._append_result(text)

    def _append_result(self, text: str) -> None:
        if len(text) > self._rendered_chars:
            cursor = QTextCursor(self.result_document)
            cursor.movePosition(QTextCursor.MoveOperation.End)
            position = cursor.position()
            cursor.insertText(text[self._rendered_chars :])
            self._rendered_chars = len(text)
            self.result_added.emit(position)

    @Slot(object)
    def _show_finished(self, result: JobResult | FileJobResult) -> None:
        file_result = result if isinstance(result, FileJobResult) else None
        if isinstance(result, FileJobResult):
            result = result.preview
        else:
            self._show_text_result(result)
        detected = result.detected_source
        if (
            not result.cancelled
            and self.source_language == Language.AUTO
            and detected is not None
            and detected.can_be_target
        ):
            self.detected_source = detected
            self.state_changed.emit()
        if file_result is not None:
            self.file_finished.emit(file_result)
        if result.cancelled:
            message = self.cancelled_text(self.job_cost)
        elif file_result is not None:
            message = self.tr("Translation complete.")
        else:
            message = self.outcome_text
        self.message_changed.emit(message)

    def cancelled_text(self, cost: JobCost | None) -> str:
        text = self.tr("Translation cancelled.")
        if cost is None or not cost.amount:
            return text
        charged = self.tr("Google may have charged {cost}.").format(cost=cost.amount)
        return f"{text} {charged}"

    def _show_text_result(self, result: JobResult) -> None:
        source_text = document_text(self.source_document)
        self._append_result(result.text)
        cost, partly = self.job_cost, result.cancelled or None in result.chunk_providers
        # A cancelled text without any request has cost nothing, and nothing came from the cache.
        if partly and (cost is None or cost.is_used or not result.cancelled):
            self._partly[self.source_document] = self.languages
            self._costs[self.source_document] = cost
            self.state_changed.emit()
        if result.cancelled:
            return
        if result.annotations is not None:
            self.annotated.emit(result.annotations, source_text, result.text, False)
        # A skipped part is still in the source language.
        if None not in result.chunk_providers:
            self._mark_current(
                source_text,
                result.text,
                ", ".join(dict.fromkeys(filter(None, result.chunk_providers))),
                result.annotations,
                missing_terms=result.missing_terms,
                made_with=self.glossaries_of(result),
                cost=self.job_cost,
                options=self.running_options,
                detected=result.detected_source,
                translated_from=result.translated_from,
            )

    def glossaries_of(self, result: JobResult) -> MadeWith | None:
        """The glossaries behind the last translation. The AI mode has its own."""
        if self._running_glossaries is None:
            return None
        return MadeWith.by(result, self._running_glossaries)

    @Slot(object)
    def _count_request(self, report: RequestReport) -> None:
        if self.job_cost is not None:
            self.job_cost.add(report)
            self.cost_changed.emit()

    @Slot()
    def _show_failure(self) -> None:
        # Provider errors reach the user through a failure dialog. This one can come from any mode.
        self.message_changed.emit(
            self.tr("Translation failed unexpectedly. Report it from About → Copy diagnostics.")
        )

    @Slot()
    def _show_history_saving(self) -> None:
        self.operations.finalize(self.tr("Saving translation to history…"))

    @Slot()
    def _show_history_save_failure(self) -> None:
        self.message_changed.emit(self.tr("Translation complete. Could not save to history."))

    @Slot(object, int)
    def _raise_failure(self, error: TranslationError, count: int) -> None:
        operations = self.operations
        if not isinstance(operations.worker, TranslationWorker) or not operations.can_cancel:
            return
        self._failure_pending = True
        self.cost_changed.emit()
        self.failure_raised.emit(
            ChunkFailure(
                operations.value + 1,
                operations.maximum,
                error,
                self.running_page,
                count,
                self.job_cost,
            )
        )

    def answer_failure(self, action: FailureAction) -> None:
        worker = self.operations.worker
        if self._failure_pending and isinstance(worker, TranslationWorker):
            self._failure_pending = False
            worker.answer_failure(action)
            self.cost_changed.emit()

    @Slot()
    def _cancelled(self) -> None:
        self._retry_waits.clear()
        self._update_retry()
        if self._failure_pending:
            self.failure_withdrawn.emit()

    @Slot(object)
    def _stopped(self, worker: Worker) -> None:
        self._failure_pending = False
        self._running_status = ""
        if isinstance(worker, TranslationWorker) and self.rate_limited:
            self._key_helps = True
        self._retry_waits.clear()
        self._update_retry()
