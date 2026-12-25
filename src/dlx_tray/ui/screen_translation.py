"""Read a selected region of the screen and show its translation in the same place (ADR-079)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import Event
from time import monotonic
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import QObject, QRect, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QImage, QScreen
from PySide6.QtQml import QQmlEngine

from dlx_tray.core.models import (
    Language,
    ProviderUnavailableError,
    RateLimitedError,
    TranslationError,
)
from dlx_tray.core.pipeline import FailureAction, JobResult
from dlx_tray.core.retry import whole_seconds
from dlx_tray.services import ocr
from dlx_tray.services.ocr import Recognition
from dlx_tray.ui.images_page import PictureProvider, ScaledPicture
from dlx_tray.ui.overlay_window import OverlayWindow
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.workers import TranslationWorker

if TYPE_CHECKING:
    from PIL.Image import Image

    from dlx_tray.services.placement import Place
    from dlx_tray.ui.overlay_text import DrawnText

log = logging.getLogger(__name__)

type Stage = Literal["reading", "unsure", "translating", "done", "same", "empty", "failed"]
type Choice = Literal["", "source", "target"]
_PARAGRAPH = "\n\n"
_PICTURES = "overlay"


@dataclass(frozen=True, slots=True)
class ScreenTranslator:
    """What the view needs from the app to translate with DLX."""

    # Without DLX there is no worker, and the status says why.
    make_worker: Callable[[str, Language, Language], TranslationWorker | None]
    status: Callable[[], str]
    cooldown_deadline: Callable[[], float]
    # Another translation runs, and a second one would reach the rate limit sooner.
    is_busy: Callable[[], bool]


@dataclass(frozen=True, slots=True)
class _Read:
    """The places of a region, and what is known about their language."""

    pixels: Image
    places: list[Place]
    language: Language
    unsure: bool
    suggestion: Language | None


class _Step[T](QThread):
    """Compute something without blocking the interface."""

    def __init__(self, work: Callable[[], T], parent: QObject) -> None:
        super().__init__(parent)
        self._work = work
        self.result: T | None = None
        self.error: type[Exception] | None = None

    def run(self) -> None:
        try:
            self.result = self._work()
        except ocr.OcrCancelledError:
            self.error = ocr.OcrCancelledError
        except Exception as exc:
            # The message could contain the text.
            log.warning("Could not translate a region of the screen (%s)", type(exc).__name__)
            self.error = type(exc)


class _Request(QObject):
    """Run a translation worker in its own thread. Lives in the thread of the interface."""

    answered = Signal(object)
    failed = Signal(object)
    limited = Signal()
    stopped = Signal()

    def __init__(self, worker: TranslationWorker, parent: QObject) -> None:
        super().__init__(parent)
        self._worker = worker
        self._error: TranslationError | None = None
        self._thread = thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.chunk_failed.connect(self._chunk_failed)
        worker.dlx_rate_limited.connect(self.limited)
        worker.finished.connect(self._finished)
        worker.failed.connect(self._broken)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self.stopped)

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._worker.cancel()

    def wait(self) -> None:
        self._thread.quit()
        self._thread.wait()

    @Slot(object)
    def _chunk_failed(self, error: TranslationError) -> None:
        self._error = error
        self._worker.answer_failure(FailureAction.CANCEL)

    @Slot(object)
    def _finished(self, result: JobResult) -> None:
        if self._error is not None or result.cancelled or result.error is not None:
            self.failed.emit(self._error or result.error)
        else:
            self.answered.emit(result)

    @Slot()
    def _broken(self) -> None:
        self.failed.emit(None)


class ScreenTranslation(QObject):
    """One region at a time. A new one replaces it."""

    changed = Signal()
    announced = Signal(str)
    # The view opened or closed.
    active_changed = Signal()
    # The picture, and what was read in it unless that was nothing.
    edit_requested = Signal(QImage, object)
    # Read the same region again.
    repeat_requested = Signal()
    # The user chose a target language here.
    target_chosen = Signal(Language)
    # The user chose the language of the text here.
    source_chosen = Signal(Language)

    def __init__(
        self,
        engine: QQmlEngine,
        provider: PictureProvider,
        names: Mapping[Language, str],
        parent: QObject,
        *,
        target: Language | None = None,
        source: Language | None = None,
    ) -> None:
        super().__init__(parent)
        self._provider = provider
        self._names = names
        self._views = OverlayWindow(engine, self)
        self.translator: ScreenTranslator | None = None
        self._cancel = Event()
        # Also the work whose result nobody waits for.
        self._running: set[_Step | _Request] = set()
        self._current: _Step | _Request | None = None
        self._stage: Stage = "reading"
        self._problem = ""
        self._picture = QImage()
        self._pixels: Image | None = None
        self._places: list[Place] = []
        self._texts: list[str] = []
        self._drawn: list[DrawnText] = []
        self._detected: Language | None = None
        # The last choice on the bar. Without one the language of the Text page is used.
        self.chosen_target = target
        self._target = Language.UK
        # The same for the text. Without a choice the Images page decides.
        self.chosen_source = source
        self._source = Language.AUTO
        # The models that have read the text, and the ones that would read it better.
        self._read_in = Language.AUTO
        self._suggestion: Language | None = None
        # The pair of the shown text, if the languages were swapped after it was read.
        self._read_pair: tuple[Language, Language] | None = None
        self._choosing: Choice = ""
        # The list has opened by itself, so the keys still belong to the view.
        self._offered = False
        # The last region cannot be read again. Stays until the user does something else.
        self._lost_monitor = False
        self._revision = 0
        self._drawing = 0
        self._original = False
        self._lacks_terms = False
        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._show_limit)

    # Values and actions for QML

    @qt_property(str, notify=changed)
    def stage(self) -> str:
        return self._stage

    @qt_property(bool, notify=changed)
    def waiting(self) -> bool:
        return self._stage in ("reading", "translating")

    @qt_property(str, notify=changed)
    def message(self) -> str:
        if self._lost_monitor:
            return self.tr("The monitor has changed. Select the area again.")
        if self._problem:
            return self._problem
        if self._stage == "reading":
            return self.tr("Reading the text…")
        if self._stage == "translating":
            return self.tr("Translating…")
        if self._stage == "unsure":
            return self.note
        if self._stage == "same":
            return self.tr("The text is already in this language: {language}").format(
                language=self._names[(self._read_pair or self.pair)[1]]
            )
        if self._original:
            return self.tr("Original")
        if self.doubtful:
            return self.tr("Possible errors")
        return f"{self.source_name} → {self.target_name}"

    @qt_property(str, notify=changed)
    def status(self) -> str:
        """The message for the bar, which already names the languages."""
        plain = self._stage == "done" and self.tone == "done" and not self._original
        return "" if plain or self._stage == "unsure" else self.message

    @qt_property(str, notify=changed)
    def note(self) -> str:
        """A longer message beside the bar."""
        if self._stage == "unsure":
            if self._suggestion is not None:
                return self.tr(
                    "The text seems to be in another language: {language}. Nothing was sent."
                ).format(language=self._names[self._suggestion])
            return self.tr(
                "Could not tell the language of the text. Nothing was sent. Choose it from the "
                "list. If it is not there, the app cannot read it."
            )
        if self._stage == "empty" and self._choosing == "source":
            return self.tr("If there is a text, choose its language.")
        if self._read_pair is not None:
            return self.tr("The languages have changed, nothing was sent. R: read again.")
        return self.tr("Some glossary terms were not used") if self.lacks_terms else ""

    @qt_property(bool, notify=changed)
    def translated(self) -> bool:
        """Whether a translation is in sight, perhaps while the next one is on its way."""
        return bool(self._drawn)

    @qt_property(int, notify=changed)
    def drawing(self) -> int:
        """Changes with every translation that is shown."""
        return self._drawing

    @qt_property(str, notify=changed)
    def tone(self) -> str:
        if self._stage in ("empty", "failed", "unsure") or self._problem or self._lost_monitor:
            return "problem"
        if self.waiting:
            return "wait"
        return "problem" if self.doubtful else "done"

    @qt_property(bool, notify=changed)
    def doubtful(self) -> bool:
        return self._stage == "done" and any(place.doubtful for place in self._places)

    @qt_property(bool, notify=changed)
    def lacks_terms(self) -> bool:
        """Whether glossary terms of the region are not in its translation."""
        return bool(self._drawn) and self._lacks_terms

    @qt_property(bool, notify=changed)
    def original(self) -> bool:
        return self._original

    @qt_property(bool, notify=changed)
    def can_edit(self) -> bool:
        return self._stage != "reading"

    @qt_property(bool, notify=changed)
    def can_copy(self) -> bool:
        return bool(self._drawn) or self._stage == "same"

    @qt_property(str, notify=changed)
    def picture(self) -> str:
        return f"image://pictures/{_PICTURES}/{self._revision}"

    @qt_property(str, notify=changed)
    def cleaned_picture(self) -> str:
        return f"image://pictures/{_PICTURES}-clean/{self._drawing}" if self._drawn else ""

    @qt_property("QVariantList", notify=changed)
    def texts(self) -> list[dict[str, object]]:
        return [
            {
                "x": item.rect.x(),
                "y": item.rect.y(),
                "width": item.rect.width(),
                "height": item.rect.height(),
                "picture": f"image://pictures/{_PICTURES}-{index}/{self._drawing}",
                "text": item.text,
                "cut": item.cut,
                "doubtful": item.doubtful,
            }
            for index, item in enumerate(self._drawn)
        ]

    @qt_property(str, notify=changed)
    def text(self) -> str:
        """All of the translation, for the clipboard and a screen reader."""
        return _PARAGRAPH.join(self._texts)

    # Languages

    @qt_property("QVariantList", notify=changed)
    def languages(self) -> list[dict[str, str]]:
        """What the open list offers."""
        return [
            {"code": language.value, "name": name}
            for language, name in self._names.items()
            if (language in ocr.MODELS if self._choosing == "source" else language.can_be_target)
        ]

    @qt_property(str, notify=changed)
    def chosen_code(self) -> str:
        return (self._source if self._choosing == "source" else self._target).value

    @qt_property(str, notify=changed)
    def target_code(self) -> str:
        return self._target.value

    @qt_property(str, notify=changed)
    def source_code(self) -> str:
        return self._source.value

    @property
    def _known_source(self) -> Language | None:
        """The language of the text, chosen or found."""
        if self._source is not Language.AUTO:
            return self._source
        found = self._detected or self._read_in
        return found if found in ocr.MODELS and found is not Language.AUTO else None

    @qt_property(str, notify=changed)
    def source_name(self) -> str:
        return self._names[self._known_source or Language.AUTO]

    @qt_property(str, notify=changed)
    def source_short(self) -> str:
        """The same for a bar without room for names."""
        known = self._known_source
        return known.value if known is not None else self.tr("Auto")

    @qt_property(str, notify=changed)
    def suggested_name(self) -> str:
        """The language that a button offers instead of the chosen one."""
        return self._names[self._suggestion] if self._suggestion is not None else ""

    @qt_property(str, notify=changed)
    def suggested_code(self) -> str:
        return self._suggestion.value if self._suggestion is not None else ""

    @property
    def pair(self) -> tuple[Language, Language]:
        return self._source, self._target

    @qt_property(str, notify=changed)
    def target_name(self) -> str:
        return self._names[self._target]

    @qt_property(str, notify=changed)
    def choosing(self) -> str:
        """Which list of languages is open: `source`, `target` or nothing."""
        return self._choosing

    @qt_property(bool, notify=changed)
    def offered(self) -> bool:
        """Whether the list has opened by itself."""
        return self._offered

    @Slot(str)
    def show_languages(self, choice: Choice) -> None:
        if choice != self._choosing or self._offered:
            self._choosing = choice
            self._offered = False
            self.changed.emit()

    @Slot(str)
    def choose_language(self, code: str) -> None:
        if self._choosing == "source":
            self.choose_source(code)
        else:
            self.choose_target(code)

    @Slot(str)
    def choose_source(self, code: str) -> None:
        """Read the same picture again with the models of this language."""
        self._begin_action()
        source = Language(code)
        settled = self._stage not in ("unsure", "empty") and self._read_pair is None
        if not self.is_active or (source is self._source and settled):
            return
        self._source = self.chosen_source = source
        self.source_chosen.emit(source)
        self._read_picture(chosen=True)

    @Slot()
    def read_as_suggested(self) -> None:
        """Only for this region, because the app and not the user has named the language."""
        if self._stage == "unsure" and self._suggestion is not None:
            self._begin_action()
            self._source = self._suggestion
            self._read_picture(chosen=True)

    @Slot()
    def keep_language(self) -> None:
        """The user has looked at the text and trusts the reading."""
        if self._stage == "unsure" and self._places:
            self._begin_action()
            self._suggestion = None
            self._translate()

    @qt_property(bool, notify=changed)
    def can_keep(self) -> bool:
        return self._stage == "unsure" and bool(self._places)

    @qt_property(bool, notify=changed)
    def can_swap(self) -> bool:
        source = self._known_source
        return not self.waiting and source not in (None, self._target.partition("-")[0])

    @Slot()
    def swap(self) -> None:
        """Change the pair for the next reading. It is not kept for other regions."""
        source = self._known_source
        if not self.can_swap or source is None:
            return
        self._begin_action()
        before, swapped = self.pair, (Language(self._target.partition("-")[0]), source)
        if self._read_pair is not None:
            (self._source, self._target), self._read_pair = self._read_pair, None
            self._change(announce=True)
            return
        self._source, self._target = swapped
        if self._places and self._stage != "unsure":
            # Nothing is sent before the user asks for it.
            self._read_pair = before
            self._change()
            self.announced.emit(self.note)
        else:
            self._read_picture()

    @Slot(str)
    def choose_target(self, code: str) -> None:
        """Translate the recognised text into another language, without reading it again."""
        self._begin_action()
        target = Language(code)
        if not self.is_active or target is self._target:
            return
        self._target = self.chosen_target = target
        self.target_chosen.emit(target)
        if self._places and self._stage != "unsure":
            self._translate()
        else:
            self._change()

    @Slot()
    def escape(self) -> None:
        """Close the list first, then the view."""
        if self._choosing:
            self.show_languages("")
        else:
            self.dismiss()

    @Slot()
    def repeat(self) -> None:
        if self.is_active:
            self._begin_action()
            self.repeat_requested.emit()

    def show_lost_monitor(self) -> None:
        """Explain why the region cannot be read again. The translation stays."""
        self._lost_monitor = True
        self._change(announce=True)

    @Slot()
    def show_original(self) -> None:
        self._begin_action()
        if self._drawn:
            self._original = not self._original
            self._change()
            # The message can be about the next translation and its language.
            self.announced.emit(self.tr("Original") if self._original else self.tr("Translation"))

    def _begin_action(self) -> None:
        """Whatever the user does next closes the list and answers the warning."""
        if self._lost_monitor or self._choosing:
            self._lost_monitor = self._offered = False
            self._choosing = ""
            self.changed.emit()

    @Slot()
    def copy(self) -> None:
        self._begin_action()
        if self.can_copy:
            QGuiApplication.clipboard().setText(self.text)

    @Slot()
    def edit(self) -> None:
        if self.is_active and self.can_edit:
            picture, places = self._picture, self._places
            known = (
                Recognition(
                    _PARAGRAPH.join(place.text for place in places),
                    any(place.doubtful for place in places),
                    fragments=tuple(line for place in places for line in place.lines),
                    language=self._read_in,
                    unsure=self._stage == "unsure",
                    suggestion=self._suggestion,
                )
                if places
                else None
            )
            self.dismiss()
            self.edit_requested.emit(picture, known)

    @Slot()
    def retry(self) -> None:
        self._begin_action()
        if self._stage == "failed" and self._places:
            self._translate()

    @Slot()
    def dismiss(self) -> None:
        """Close at once. Work that cannot be stopped ends in the background."""
        self._leave_work()
        if self.is_active:
            self._views.close()
            self._forget()
            self.active_changed.emit()

    # Interface for the shell

    @property
    def is_active(self) -> bool:
        return self._views.is_open

    def start(
        self, picture: QImage, screen: QScreen, area: QRect, source: Language, target: Language
    ) -> None:
        """Translate a region, given in the pixels of its monitor."""
        self._leave_work()
        self._forget()
        self._picture = picture
        self._source, self._target = source, target
        self._revision += 1
        self._provider.images[_PICTURES] = picture
        self._views.open(screen, area)
        self._read_picture()
        self.active_changed.emit()

    def _read_picture(self, *, chosen: bool = False) -> None:
        """Read the region from the picture that was taken, whatever the screen shows now.

        A language that was chosen for this text is doubted only for a better one.
        """
        self._leave_work()
        self._forget_text()
        self._stage = "reading"
        self._change(announce=True)
        picture, source = self._picture, self._source
        cancel = self._cancel = Event()

        def read() -> _Read:
            # Loaded with the first region, because the start of the app does not need them.
            from dlx_tray.services.placement import find_places
            from dlx_tray.ui.overlay_text import FontMetrics, to_rgb

            found = ocr.recognize(
                ScaledPicture(picture),
                source,
                cancel=cancel,
                reviewed=False,
                trusted=chosen and source is not Language.AUTO,
            )
            if cancel.is_set():
                raise ocr.OcrCancelledError
            pixels = to_rgb(picture)
            places = find_places(pixels, found.fragments, FontMetrics())
            return _Read(pixels, places, found.language, found.unsure, found.suggestion)

        self._run(_Step(read, self), self._read)

    def wait(self) -> None:
        """Join every thread before the app ends."""
        self.dismiss()
        for work in tuple(self._running):
            work.wait()

    def release(self) -> None:
        """Destroy the QML objects before the engine."""
        self.dismiss()
        self._views.release()

    # Workflow

    def _change(self, *, announce: bool = False) -> None:
        self.changed.emit()
        if announce:
            self.announced.emit(self.message)

    def _forget(self) -> None:
        for name in [name for name in self._provider.images if name.startswith(_PICTURES)]:
            del self._provider.images[name]
        self._picture = QImage()
        self._forget_text()

    def _forget_text(self) -> None:
        self._pixels = None
        self._places, self._texts, self._drawn = [], [], []
        self._detected = self._suggestion = None
        self._read_in = Language.AUTO
        self._problem = ""
        self._choosing = ""
        self._original = self._lacks_terms = self._lost_monitor = self._offered = False
        self._read_pair = None

    def _leave_work(self) -> None:
        self._cancel.set()
        self._leave_translation()

    def _leave_translation(self) -> None:
        self._countdown.stop()
        if isinstance(self._current, _Request):
            self._current.cancel()
        self._current = None

    def _run[T](self, step: _Step[T], done: Callable[[_Step[T]], None]) -> None:
        self._current = step
        self._running.add(step)

        def finished() -> None:
            step.wait()
            self._running.discard(step)
            step.deleteLater()
            if step is self._current:
                self._current = None
                done(step)

        step.finished.connect(finished)
        step.start()

    def _fail(self, message: str, stage: Stage = "failed") -> None:
        self._countdown.stop()
        self._stage = stage
        self._problem = message
        self._change(announce=True)

    def _read(self, step: _Step[_Read]) -> None:
        if step.result is None:
            if step.error is ocr.OcrTimeoutError:
                message = self.tr("Reading takes too long. Select a smaller area.")
            elif step.error is ocr.OcrUnavailableError:
                message = self.tr("Could not start the text recognition. Install DLX Tray again.")
            else:
                message = self.tr("Could not read the text. Select a smaller area.")
            self._fail(message, "empty")
            return
        read = step.result
        self._pixels, self._places = read.pixels, read.places
        self._read_in, self._suggestion = read.language, read.suggestion
        if self._places and not read.unsure:
            self._translate()
        elif self._places or read.suggestion is not None:
            self._stage = "unsure"
            # With an offer the list would only hide it.
            if read.suggestion is None:
                self._offer_languages()
            self._change(announce=True)
        else:
            self._offer_languages()
            self._fail(self.tr("No text found"), "empty")

    def _offer_languages(self) -> None:
        """Open the list by itself, unless the user is just looking at the other one."""
        self._offered = self._choosing != "target"
        if self._offered:
            self._choosing = "source"

    def _translate(self) -> None:
        assert self.translator is not None
        if self._read_pair is not None:
            # The text was read in the other language of the pair.
            self._read_picture()
            return
        self._leave_translation()
        if self.translator.is_busy():
            self._fail(self.tr("Another translation is running"))
            return
        self._problem = ""
        text = _PARAGRAPH.join(place.text for place in self._places)
        worker = self.translator.make_worker(text, self._source, self._target)
        if worker is None:
            self._fail(self.translator.status())
            return
        self._stage = "translating"
        self._change(announce=True)
        request = _Request(worker, self)
        self._current = request
        self._running.add(request)
        request.limited.connect(self._limited)
        request.answered.connect(self._answered)
        request.failed.connect(self._failed)
        request.stopped.connect(self._stopped)
        request.start()

    @Slot()
    def _stopped(self) -> None:
        request = self.sender()
        assert isinstance(request, _Request)
        request.wait()
        self._running.discard(request)
        if request is self._current:
            self._current = None
        request.deleteLater()

    @Slot()
    def _limited(self) -> None:
        if self.sender() is self._current:
            self._countdown.start()
            self._show_limit()

    @Slot()
    def _show_limit(self) -> None:
        assert self.translator is not None
        seconds = whole_seconds(self.translator.cooldown_deadline() - monotonic())
        starts = not self._problem
        if self._stage == "translating":
            text = self.tr("DLX limit, trying again in {seconds} s")
        else:
            text = self.tr("DLX limit, try again in {seconds} s")
        self._problem = text.format(seconds=seconds) if seconds > 0 else ""
        if seconds <= 0:
            self._countdown.stop()
            if self._stage == "failed":
                self._problem = self.tr("DLX was rate-limited. Try again.")
        self._change(announce=starts)

    @Slot(object)
    def _failed(self, error: TranslationError | None) -> None:
        if self.sender() is not self._current:
            return
        if isinstance(error, RateLimitedError):
            self._fail(self.tr("DLX was rate-limited. Try again."))
            self._countdown.start()
            self._show_limit()
        elif isinstance(error, ProviderUnavailableError):
            self._fail(self.tr("DLX is unavailable"))
        else:
            self._fail(self.tr("The translation failed"))

    @Slot(object)
    def _answered(self, result: JobResult) -> None:
        if self.sender() is not self._current:
            return
        self._countdown.stop()
        self._problem = ""
        texts = [" ".join(text.split()) for text in result.text.split(_PARAGRAPH)]
        places, picture, pixels = self._places, self._picture, self._pixels
        if len(texts) != len(places) or not all(texts):
            # A paragraph in the wrong place would be worse than none.
            self._fail(self.tr("The translation failed"))
            return
        self._detected = result.detected_source
        self._original = False
        if texts == [place.text for place in places]:
            self._texts, self._drawn = texts, []
            self._stage = "same"
            self._change(announce=True)
            return
        from dlx_tray.ui.overlay_text import Label, draw_translations

        assert pixels is not None
        colours = Label(*self._views.label_colours)
        scale = self._views.scale
        self._run(
            _Step(lambda: draw_translations(picture, pixels, places, texts, colours, scale), self),
            lambda step: self._show(step, texts, bool(result.missing_terms)),
        )

    def _show(
        self, step: _Step[tuple[QImage, list[DrawnText]]], texts: list[str], lacks_terms: bool
    ) -> None:
        if step.result is None:
            self._fail(self.tr("The translation failed"))
            return
        cleaned, self._drawn = step.result
        self._texts = texts
        self._lacks_terms = lacks_terms
        self._drawing += 1
        self._provider.images[f"{_PICTURES}-clean"] = cleaned
        for index, item in enumerate(self._drawn):
            self._provider.images[f"{_PICTURES}-{index}"] = item.image
        self._stage = "done"
        self._change(announce=True)
