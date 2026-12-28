"""Translate the text page after each pause in typing."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event
from time import monotonic
from typing import Literal

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from dlx_tray.core.glossary_terms import ChosenTerms
from dlx_tray.core.models import (
    Formality,
    Language,
    LocalCooldownError,
    MissingTerm,
    RateLimitedError,
    TermGlossary,
    TranslationCancelledError,
    TranslationResult,
)
from dlx_tray.core.retry import whole_seconds
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController, document_text

log = logging.getLogger(__name__)

_TYPING_PAUSE_MS = 800
_COOLDOWN_TICK_MS = 200
# A longer text cannot fit one request, so it is not even read after an edit.
_MAX_CHARS = 10_000

type _Input = tuple[str, Language, Language]


@dataclass(frozen=True, slots=True)
class _Answer:
    """A translation with what was asked for. The glossaries can change on its way."""

    content: _Input
    glossaries: tuple[TermGlossary, ...]
    result: TranslationResult
    missing_terms: tuple[MissingTerm, ...]


type _State = Literal["", "translating", "paused", "stopped", "too_long", "failed"]


class _Request(QThread):
    def __init__(
        self,
        request: SingleRequest,
        content: _Input,
        formality: Formality,
        glossaries: tuple[TermGlossary, ...],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.cancel = Event()
        self.result: TranslationResult | None = None
        self.missing_terms: tuple[MissingTerm, ...] = ()
        # The text fits one request only without its glossary terms.
        self.too_long = False
        self.glossaries = glossaries
        self.error: Exception | None = None
        self._request = request
        self._formality = formality

    def run(self) -> None:
        try:
            text, source, target = self.content
            terms = _insertable_terms(self.glossaries, source, target)
            # The search for many terms takes too long for the thread of the interface.
            if terms and not self._request.fits(text, terms):
                self.too_long = True
                return
            result = self._request.translate(*self.content, self._formality, self.cancel, terms)
            self.missing_terms = ChosenTerms(self.glossaries, source, target).missing(
                (text,), result.text, result.detected_source
            )
            self.result = result
        except TranslationCancelledError:
            self.cancel.set()
        except Exception as exc:
            # The message of an exception could contain the text.
            log.warning("Automatic translation failed (%s)", type(exc).__name__)
            # Drop the traceback, which would keep this thread object alive.
            self.error = exc.with_traceback(None)


def _insertable_terms(
    glossaries: tuple[TermGlossary, ...], source: Language, target: Language
) -> ChosenTerms:
    """Return no terms for an unknown source, which could need a second request."""
    return ChosenTerms(() if source is Language.AUTO else glossaries, source, target)


class AutomaticTranslation(QObject):
    """Send one DLX request at a time and drop every answer to an earlier text."""

    changed = Signal()
    # The user changed the option.
    switched = Signal(bool)
    # The cooldown text for the status line, or nothing.
    pause_changed = Signal(str)
    # A new translation is in sight.
    translated = Signal()
    # Something the user should know although the typing goes on.
    announced = Signal(str)
    # The last request ended.
    stopped = Signal()

    def __init__(
        self,
        translation: TranslationController,
        parent: QObject | None = None,
        *,
        enabled: bool = False,
        formality: Formality = Formality.DEFAULT,
    ) -> None:
        super().__init__(parent)
        self._translation = translation
        self._source = translation.source_document
        self._result = translation.result_document
        self._enabled = enabled
        self._formality = formality
        self._make_request: SingleRequest | None = None
        self._unavailable = ""
        self._locked = ""
        self._cooldown_deadline: Callable[[], float] = lambda: 0.0
        self._state: _State = ""
        self._request: _Request | None = None
        # The latest text waits for a request, a connection or the end of another operation.
        self._waiting = False
        # The current text already got a 429 once.
        self._limited = False
        self._deadline = 0.0
        # A problem is announced once and not after every pause.
        self._announced: _State = ""
        # Undoing an edit brings this back without a request.
        self._last: _Answer | None = None
        self._glossaries: tuple[TermGlossary, ...] = ()
        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(_TYPING_PAUSE_MS)
        self._typing.timeout.connect(self._translate)
        self._cooldown = QTimer(self)
        self._cooldown.setInterval(_COOLDOWN_TICK_MS)
        self._cooldown.timeout.connect(self._count_down)
        self._source.contentsChanged.connect(self._input_changed)
        translation.languages_changed.connect(self._input_changed)
        translation.started.connect(self._other_started)
        translation.state_changed.connect(self._state_changed)

    # Values and actions for QML

    @qt_property(bool, notify=changed)
    def enabled(self) -> bool:
        return self._enabled and not self._unavailable

    @qt_property(bool, notify=changed)
    def available(self) -> bool:
        return not self._unavailable

    @qt_property(bool, notify=changed)
    def outdated(self) -> bool:
        """Whether the shown result belongs to an earlier text and a new one is expected."""
        translation = self._translation
        return self.enabled and not translation.is_current and not translation.operations.is_busy

    @qt_property(str, notify=changed)
    def state(self) -> str:
        if self._unavailable:
            return "unavailable"
        if not self._enabled:
            return ""
        if self._translation.is_current:
            return "current"
        return self._state or ("outdated" if self._is_idle else "")

    @property
    def expects_answer(self) -> bool:
        """Whether a translation of the present text comes without the user."""
        return (
            self.enabled
            and self._shown
            and self._make_request is not None
            and self._state in ("", "translating")
            and (self._typing.isActive() or self._waiting or self._request is not None)
        )

    @property
    def _is_idle(self) -> bool:
        """Whether a text without its translation waits for the user."""
        return not (
            not self._translation.has_source
            or self._waiting
            or self._typing.isActive()
            or self._request is not None
            or self._translation.operations.is_busy
        )

    @qt_property(str, notify=changed)
    def note(self) -> str:
        state = self.state
        if state == "unavailable":
            return self._unavailable
        if state == "translating":
            return self.tr("Translating…")
        if state == "current":
            return self.tr("The translation matches the text")
        if state == "paused":
            text = self.tr("Paused by the rate limit. Continuing in {seconds} s.")
            return text.format(seconds=self._seconds)
        if state == "stopped":
            return self.tr("Stopped by the rate limit. Change the text or press Translate.")
        if state == "too_long":
            return self.tr("The text is too long to translate automatically. Press Translate.")
        if state == "failed":
            return self.tr("Could not translate automatically. Press Translate.")
        if state == "outdated":
            return self.tr("Change the text or press Translate.")
        return ""

    @qt_property(str, notify=changed)
    def locked(self) -> str:
        """Why the option cannot be changed although it works."""
        return self._locked

    def lock(self, reason: str) -> None:
        self._locked = reason
        self.changed.emit()

    @Slot(bool)
    def set_enabled(self, enabled: bool) -> None:
        if enabled != self._enabled:
            self._enabled = enabled
            self.switched.emit(enabled)
            self._input_changed()

    # Connection

    def set_connection(
        self,
        request: SingleRequest | None,
        *,
        unavailable: str = "",
        cooldown_deadline: Callable[[], float] = lambda: 0.0,
        formality: Formality | None = None,
        by_switch: bool = False,
    ) -> None:
        """Take what a request needs, nothing while DLX starts, or why the mode has no DLX.

        The switch between the standard translation and AI sends nothing, so after ``by_switch``
        a text without its translation waits for the next edit.
        """
        self._make_request = request
        self._cooldown_deadline = cooldown_deadline
        if formality is not None:
            self._formality = formality
        if unavailable != self._unavailable:
            self._unavailable = unavailable
            if by_switch:
                self._drop()
            else:
                # The text can have changed while the option was unavailable.
                self._input_changed()
        self._state_changed()

    def set_glossaries(self, glossaries: tuple[TermGlossary, ...]) -> None:
        """Use these glossaries for the next text. The shown translation stays."""
        if glossaries != self._glossaries:
            self._glossaries = glossaries

    # Workflow

    def _drop(self, state: _State = "") -> None:
        """Forget the planned translation and the answer of a running request."""
        self._typing.stop()
        self._waiting = self._limited = False
        if self._request is not None:
            self._request.cancel.set()
        self._set_state(state)

    @Slot()
    def _input_changed(self) -> None:
        length = self._source.characterCount() - 1
        if not self.enabled or length == 0:
            self._drop()
            if self.enabled:
                self._result.clear()
        elif length > _MAX_CHARS:
            self._drop("too_long")
        else:
            # These notes stay in sight while the user types.
            self._drop(self._state if self._state in ("paused", "too_long") else "")
            self._typing.start()
        self.changed.emit()

    @Slot()
    def _other_started(self) -> None:
        # A translation of a file leaves the text page alone.
        if self._shown:
            self._drop()

    @property
    def _shown(self) -> bool:
        return self._translation.source_document is self._source

    @property
    def _can_start(self) -> bool:
        translation = self._translation
        return (
            self._make_request is not None
            and self._shown
            and self._request is None
            and not translation.is_loading
            and not translation.operations.is_busy
        )

    @Slot()
    def _state_changed(self) -> None:
        if self._waiting and self._can_start:
            self._translate()
        self.changed.emit()

    @Slot()
    def _translate(self) -> None:
        self._waiting = False
        translation = self._translation
        if self._shown and translation.is_current:
            self._set_state("")
            return
        if not self._can_start:
            self._waiting = True
            if self._request is not None:
                self._set_state("translating")
            return
        assert self._make_request is not None
        text = document_text(self._source)
        content = (text, *translation.languages)
        if not text.strip():
            self._result.clear()
            self._set_state("")
            self.changed.emit()
        elif not self._make_request.fits(text):
            self._set_state("too_long")
        elif (last := self._last) and (last.content, last.glossaries) == (
            content,
            self._glossaries,
        ):
            self._show(last)
        else:
            request = _Request(self._make_request, content, self._formality, self._glossaries, self)
            self._request = request
            request.finished.connect(self._finished)
            if self._cooldown_deadline() <= monotonic():
                self._set_state("translating")
            request.start()

    def _show(self, answer: _Answer) -> None:
        self._last = answer
        self._announced = ""
        self._limited = False
        self._translation.show_automatic(
            self._source,
            self._result,
            answer.result,
            answer.missing_terms,
            answer.glossaries,
        )
        self.translated.emit()
        self._set_state("")

    @Slot()
    def _finished(self) -> None:
        request = self._request
        assert request is not None
        request.wait()
        self._request = None
        request.deleteLater()
        if not request.cancel.is_set():
            if request.result is not None:
                self._show(
                    _Answer(
                        request.content, request.glossaries, request.result, request.missing_terms
                    )
                )
            elif request.too_long:
                self._set_state("too_long")
            elif isinstance(request.error, RateLimitedError):
                self._rate_limited(request.error)
            else:
                assert request.error is not None
                self._set_state("failed")
        # Closing the window forgets the waiting text.
        self.stopped.emit()
        if self._waiting and self._can_start:
            self._translate()

    def _rate_limited(self, error: RateLimitedError) -> None:
        # A cooldown that Tray itself keeps has sent nothing.
        if not isinstance(error, LocalCooldownError):
            if self._limited:
                self._set_state("stopped")
                return
            self._limited = True
        self._deadline = max(self._cooldown_deadline(), monotonic() + (error.retry_after or 0.0))
        self._set_state("paused")

    # Cooldown

    @property
    def _seconds(self) -> int:
        return max(whole_seconds(self._deadline - monotonic()), 1)

    @Slot()
    def _count_down(self) -> None:
        if monotonic() < self._deadline:
            self._show_countdown()
            return
        self._set_state("")
        if not self._typing.isActive():
            self._translate()

    def _show_countdown(self) -> None:
        text = self.tr("DLX cooldown: {seconds} s")
        self.pause_changed.emit(text.format(seconds=self._seconds))
        self.changed.emit()

    def _set_state(self, state: _State) -> None:
        if state == self._state:
            return
        self._state = state
        if state == "paused":
            self._cooldown.start()
            self._show_countdown()
        else:
            self._cooldown.stop()
            self.pause_changed.emit("")
            self.changed.emit()
        # A long text from history is not marked as translated before it is loaded.
        problem = state in ("paused", "stopped", "too_long", "failed")
        if problem and state != self._announced and not self._translation.is_loading:
            self._announced = state
            self.announced.emit(self.note)

    # Closing

    def stop(self) -> bool:
        """Cancel. Return False if a request still runs and will emit stopped."""
        self._drop()
        return self._request is None

    def wait(self) -> None:
        self._drop()
        if self._request is not None:
            self._request.wait()
