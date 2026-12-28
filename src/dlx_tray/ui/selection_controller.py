"""Translate a selected text in its own thread and describe the progress for a popup."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QTextDocument

from dlx_tray.core.models import (
    Language,
    ProviderUnavailableError,
    RateLimitedError,
    TermGlossary,
    TranslationError,
)
from dlx_tray.core.pipeline import FailureAction, JobResult
from dlx_tray.core.retry import whole_seconds
from dlx_tray.core.second_language import second_language
from dlx_tray.services.history import Translation
from dlx_tray.ui.app_clipboard import app_clipboard
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.saved_controller import SavedTranslations
from dlx_tray.ui.term_hint import TermHint
from dlx_tray.ui.text_insertion import Insertion
from dlx_tray.ui.translation_controller import as_on_page, document_text
from dlx_tray.ui.workers import SelectionWorker, WorkerThread

if TYPE_CHECKING:
    from dlx_tray.ui._win32_hotkey import Source

Tone = Literal["done", "wait", "problem"]


# Prepares a translation into a language, or into the second one if the text needs none.
# Without a service there is nothing to prepare.
type MakeWorker = Callable[[str, Language, Language | None], SelectionWorker | None]


@dataclass(frozen=True, slots=True, eq=False)
class FinishedSelection:
    """A finished translation, with what the Text page needs to show it as its own."""

    translation: Translation
    result: JobResult
    glossaries: tuple[TermGlossary, ...]


class SelectionController(QObject):
    """The translation of a selected text, which can be replaced by another one."""

    changed = Signal()
    # A new message, without every second of a countdown.
    announced = Signal(str)
    # A translation begins, so the last one goes away.
    restarted = Signal()
    # The user chose a language for the popup, or none to follow the Text page again.
    own_chosen = Signal(object)
    # The user chose another language for texts that are already in the target language.
    second_chosen = Signal(object)
    # The Text page is to take the finished translation. The popup stays until it has done so.
    text_requested = Signal(object)
    # The translation is to replace the text in the window that it came from.
    insert_requested = Signal(str, object)
    # Emitted once nothing runs any more. The value says whether to continue in AI mode.
    finished = Signal(bool)

    def __init__(
        self,
        make_worker: MakeWorker,
        status: Callable[[], str],
        languages: Sequence[dict[str, str]],
        parent: QObject | None = None,
        *,
        saved: SavedTranslations,
        page_language: Callable[[], Language],
        cooldown_deadline: Callable[[], float],
        can_open_in_ai: Callable[[], bool],
        dlx_comes_back: Callable[[], bool],
    ) -> None:
        super().__init__(parent)
        self.document = QTextDocument(self)
        self.hint = TermHint(self)
        self.text = ""
        self._make_worker = make_worker
        self._status = status
        self._languages = list(languages)
        self._names = {language["code"]: language["name"] for language in languages}
        self._target = self._shown = Language.UK
        # The target language of the Text page.
        self._page_language = page_language
        # Whether the target is the choice of the user here, and not the one of the Text page.
        self._has_own = False
        # The choice of the user, which can be the target.
        self._second: Language | None = None
        # The second language while the present translation may still need it.
        self._next_second: Language | None = None
        self._detected: Language | None = None
        # The text needed no translation into the first target.
        self._redirected = False
        self._worker: SelectionWorker | None = None
        self._thread: QThread | None = None
        self._dlx_comes_back = dlx_comes_back
        # The text is translated as soon as DLX is ready.
        self._waits_for_dlx = False
        # Another translation starts as soon as the thread has stopped.
        self._starts_again = False
        self._cooldown_deadline = cooldown_deadline
        self._cooldown_timer = QTimer(self)
        self._cooldown_timer.setInterval(1000)
        self._cooldown_timer.timeout.connect(self._show_cooldown)
        self._translation_error = False
        self._can_open_in_ai = can_open_in_ai
        self._can_continue = True
        self._close_result: bool | None = None
        self._message = ""
        self._tone: Tone = "wait"
        # Nothing before the end of a translation, and after an error.
        self.selection: FinishedSelection | None = None
        self._star_key: bytes | None = None
        self._saved = saved
        # Whether the entry is to be there once the star that was pressed here is stored.
        self._starring: bool | None = None
        self._star_problem = ""
        # The window that the text came from.
        self._source: Source | None = None
        self._is_inserting = False
        self._insert_problem = ""
        saved.changed.connect(self.changed)
        saved.message_changed.connect(self._star_stored)

    # Values and actions for QML

    @qt_property(list)
    def languages(self) -> list[dict[str, str]]:
        return self._languages

    @qt_property(str, notify=changed)
    def target_code(self) -> str:
        """The language of the shown translation."""
        return self._shown.value

    @qt_property(str, notify=changed)
    def detected_name(self) -> str:
        return self._names.get(self._detected.value, "") if self._detected is not None else ""

    @qt_property(bool, notify=changed)
    def is_redirected(self) -> bool:
        return self._redirected and self._shown is not self._target

    @qt_property(bool, notify=changed)
    def has_own_language(self) -> bool:
        return self._has_own

    @qt_property(str, notify=changed)
    def page_language_name(self) -> str:
        return self._names.get(self._page_language().value, "")

    @qt_property(bool, notify=changed)
    def is_running(self) -> bool:
        return (self._thread is not None or self._waits_for_dlx) and self._tone == "wait"

    @qt_property(str, notify=changed)
    def message(self) -> str:
        return self._message

    @qt_property(str, notify=changed)
    def tone(self) -> str:
        return self._tone

    @qt_property(bool, notify=changed)
    def can_copy(self) -> bool:
        return not self.document.isEmpty()

    @qt_property(bool, notify=changed)
    def has_failed(self) -> bool:
        return self._tone == "problem" and self._translation_error

    @qt_property(bool, notify=changed)
    def can_retry(self) -> bool:
        return (
            self.has_failed
            and self._thread is None
            and self._close_result is None
            and self._cooldown_deadline() <= monotonic()
        )

    @qt_property(QObject)
    def term_hint(self) -> QObject:
        return self.hint

    @qt_property(bool, notify=changed)
    def offers_ai(self) -> bool:
        return self._can_open_in_ai()

    @qt_property(bool, notify=changed)
    def can_open_in_ai(self) -> bool:
        return self._can_open_in_ai() and self._can_continue and self._close_result is None

    @qt_property(bool, notify=changed)
    def can_open_in_text(self) -> bool:
        return self.selection is not None and self._can_continue and self._close_result is None

    @qt_property(bool, notify=changed)
    def can_star(self) -> bool:
        """Whether the translation can be saved or removed. A text without words has none."""
        return (
            self.selection is not None
            and bool(self.selection.translation.provider)
            and self._saved.can_change
            and self._close_result is None
        )

    @qt_property(bool, notify=changed)
    def is_starred(self) -> bool:
        return self._star_key is not None and self._saved.contains(self._star_key)

    @Slot()
    def toggle_star(self) -> None:
        if self.can_star and self.selection is not None:
            self._starring = not self.is_starred
            self._saved.toggle(self.selection.translation)

    @Slot(str)
    def _star_stored(self, message: str) -> None:
        """Tell the result here, because the main window can be out of sight."""
        if self._starring is None:
            return
        wanted, self._starring = self._starring, None
        if self.is_starred is not wanted:
            self._star_problem = message
            self._show(message, "problem", announce=False)
        elif self._message == self._star_problem:
            self._show(self.tr("Translation complete."), "done", announce=False)
        # Every press gets an answer, also the same one again.
        self.announced.emit(message)

    @Slot()
    def open_in_text(self) -> None:
        if self.can_open_in_text:
            self.text_requested.emit(self.selection)

    @qt_property(bool, notify=changed)
    def can_insert(self) -> bool:
        return (
            self.selection is not None
            and self._source is not None
            and not self._is_inserting
            and self._close_result is None
        )

    @qt_property(str, notify=changed)
    def insert_problem(self) -> str:
        """Why the translation was not inserted, and what the user can do."""
        return self._insert_problem

    @Slot()
    def insert(self) -> None:
        if self.can_insert:
            self._is_inserting = True
            self._insert_problem = ""
            self.changed.emit()
            self.insert_requested.emit(document_text(self.document), self._source)

    def insertion_ended(self, result: Insertion | None) -> None:
        """Tell how it ended, or nothing if it was about an earlier translation."""
        self._is_inserting = False
        self._insert_problem = self._describe(result) if result is not None else ""
        self.changed.emit()
        if self._insert_problem:
            self.announced.emit(self._insert_problem)

    def _describe(self, result: Insertion) -> str:
        match result:
            case Insertion.TAKEN | Insertion.CANCELLED:
                return ""
            case Insertion.NOT_COPIED:
                return self.tr(
                    "Could not copy the translation, because another program is using the "
                    "clipboard. Try again."
                )
            case Insertion.NOT_TAKEN:
                return self.tr(
                    "The program has not taken the translation yet. It is copied: if it does not "
                    "appear there, paste it yourself with Ctrl+V."
                )
            case Insertion.CLOSED:
                reason = self.tr("The window that the text came from is closed.")
            case Insertion.PROTECTED:
                reason = self.tr(
                    "That program runs as administrator, and Windows does not let text be "
                    "inserted there."
                )
            case Insertion.NOT_IN_FRONT:
                reason = self.tr("The window that the text came from did not come to the front.")
        return reason + " " + self.tr("The translation is copied. Paste it yourself: Ctrl+V.")

    @Slot()
    def copy(self) -> None:
        app_clipboard().setText(document_text(self.document))

    @Slot(str)
    def choose_language(self, code: str) -> None:
        """Translate the same text into another language, and keep it for the next ones."""
        language = Language.from_code(code)
        if self._close_result is not None or language is self._shown:
            return
        if not self._redirected:
            self._target, self._has_own = language, True
            self.own_chosen.emit(language)
        elif language.base is not self._target.base:
            self._second = language
            self.second_chosen.emit(language)
        self._start(language, None)

    @Slot()
    def follow_page(self) -> None:
        """Give up the language of the popup and use the one of the Text page again."""
        if self._close_result is not None or not self._has_own:
            return
        self._has_own = False
        self.own_chosen.emit(None)
        if self._page_language() is self._target:
            # The same translation, so nothing has to be sent.
            self.changed.emit()
        else:
            self._translate_into(self._page_language())

    @Slot()
    def retry(self) -> None:
        if self.can_retry:
            self._start(self._shown, self._next_second)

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

    def service_changed(self) -> None:
        """DLX or a key has come or gone. A waiting text goes on, or it learns why it cannot."""
        if self._waits_for_dlx and not self._dlx_comes_back():
            self._begin()
        else:
            self.changed.emit()

    def translate(
        self,
        text: str,
        own: Language | None,
        second: Language | None,
        source: Source | None = None,
    ) -> bool:
        """Show another text instead of the present one. A popup that closes takes none.

        Without a language of its own the popup uses the one of the Text page.
        """
        if self._close_result is not None:
            return False
        # The star and the Text page need the same text for the same entry.
        self.text = as_on_page(text)
        self._source = source
        self._second = second
        self._has_own = own is not None
        self._translate_into(own or self._page_language())
        return True

    def _translate_into(self, target: Language) -> None:
        self._target = target
        self._redirected = False
        self._start(target, second_language(target, self._second))

    def _start(self, target: Language, second: Language | None) -> None:
        self._shown = target
        self._next_second = second
        self._detected = None
        self.selection = self._star_key = self._starring = None
        self._insert_problem = ""
        self._translation_error = False
        self._waits_for_dlx = False
        self._cooldown_timer.stop()
        self.document.clear()
        self.hint.show(())
        self.restarted.emit()
        if self._thread is not None:
            # One request after the other, as DLX wants it.
            self._starts_again = True
            assert self._worker is not None
            self._worker.cancel()
            self._show(self.tr("Translating with DLX…"), "wait")
            return
        self._begin()

    def _begin(self) -> None:
        self._worker = worker = self._make_worker(self.text, self._shown, self._next_second)
        self._waits_for_dlx = worker is None and self._dlx_comes_back()
        if self._waits_for_dlx:
            message = self.tr("Waiting for DLX. The translation starts when it is ready.")
            self._show(message, "wait")
            return
        if worker is None:
            self._translation_error = True
            self._show(self._status(), "problem")
            return
        self._thread = thread = WorkerThread(worker, self)
        worker.redirected.connect(self._redirect)
        worker.chunk_failed.connect(self._chunk_failed)
        worker.dlx_rate_limited.connect(self._show_cooldown)
        worker.finished.connect(self._finished)
        worker.failed.connect(self._failed)
        worker.history_save_failed.connect(self._history_failed)
        thread.finished.connect(self._stopped)
        thread.start()
        self._show(self.tr("Translating with DLX…"), "wait")

    @property
    def _ignores_worker(self) -> bool:
        return self._starts_again or self._close_result is not None

    def _show(self, message: str, tone: Tone, *, announce: bool = True) -> None:
        repeated = message == self._message
        self._message = message
        self._tone = tone
        self.changed.emit()
        if announce and not repeated:
            self.announced.emit(message)

    @Slot()
    def _redirect(self) -> None:
        if self._ignores_worker:
            return
        assert self._next_second is not None
        self._redirected = True
        self._shown = self._next_second
        self._next_second = None
        self.changed.emit()

    @Slot(object)
    def _chunk_failed(self, error: TranslationError) -> None:
        if self._worker is not None:
            self._worker.answer_failure(FailureAction.CANCEL)
        if self._ignores_worker:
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
        if self._ignores_worker:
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
        if self._ignores_worker:
            return
        self.document.setPlainText(result.text)
        self._detected = result.detected_source
        self.hint.show(result.missing_terms)
        if result.cancelled or self._translation_error:
            self.changed.emit()
        else:
            self._keep(result)
            self._cooldown_timer.stop()
            self._show(self.tr("Translation complete."), "done")

    def _keep(self, result: JobResult) -> None:
        """Keep the translation as the Text page would have made it with a detected language."""
        assert self._worker is not None
        translation = Translation(
            source_lang=Language.AUTO,
            target_lang=self._shown,
            source_text=self.text,
            target_text=result.text,
            provider=", ".join(dict.fromkeys(filter(None, result.chunk_providers))),
            annotations=result.annotations,
        )
        self._star_key = translation.key
        self.selection = FinishedSelection(translation, result, self._worker.glossaries)

    @Slot()
    def _failed(self) -> None:
        if not self._ignores_worker and not self._translation_error:
            self._translation_error = True
            self._cooldown_timer.stop()
            message = self.tr(
                "Translation failed unexpectedly. Report it from About → Copy diagnostics."
            )
            self._show(message, "problem")

    @Slot()
    def _history_failed(self) -> None:
        if not self._ignores_worker:
            message = self.tr("Translation complete. Could not save to history.")
            self._show(message, "problem")

    # Closing

    def _close(self, open_in_ai: bool) -> None:
        if self._close_result is not None:
            # The end of the app counts more than the way to the AI mode.
            self._close_result = self._close_result and open_in_ai
            return
        self._close_result = open_in_ai
        self._starts_again = self._waits_for_dlx = False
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
        if self._close_result and not self._can_continue:
            # The main window has begun something else. The text must not get lost.
            self._close_result = None
            self._translation_error = True
            self._show(
                self.tr("The main window is busy now. Open the text in AI later."), "problem"
            )
        elif self._close_result is not None:
            self.finished.emit(self._close_result)
        elif self._starts_again:
            self._starts_again = False
            self._start(self._shown, self._next_second)
        else:
            # Now the user can try again.
            self.changed.emit()

    def stop_workers(self) -> None:
        self._starts_again = False
        if self._thread is not None:
            if self._worker is not None:
                self._worker.cancel()
            self._thread.wait()
