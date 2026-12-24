"""Tell whether the shown translation would be another one with the glossaries of now."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from threading import Event

from PySide6.QtCore import QObject, Qt, QThread, Signal, SignalInstance, Slot

from dlx_tray.core.glossary_terms import ChosenTerms
from dlx_tray.core.models import Language, MissingTerm, TermGlossary
from dlx_tray.ui.glossary_controller import GlossaryController
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import MadeWith


@dataclass(frozen=True, slots=True)
class Shown:
    """The translation on a page."""

    # The same object as long as nobody translates again.
    identity: object
    source: Language
    target: Language
    detected: Language | None
    made_with: MadeWith
    # The glossaries that the present hint about missing terms belongs to.
    hinted: tuple[TermGlossary, ...]
    # The parts of the source and the whole translation. A thread asks for them.
    read: Callable[[], tuple[Sequence[str], str]]


class _Comparison(QThread):
    """The search for many terms in a long text takes too long for the thread of the interface."""

    def __init__(self, shown: Shown, now: MadeWith, parent: QObject) -> None:
        super().__init__(parent)
        self._shown = shown
        self.now = now
        self.cancel = Event()
        self.differs = False
        self.missing: tuple[MissingTerm, ...] = ()

    def run(self) -> None:
        shown = self._shown
        source, target, detected = shown.source, shown.target, shown.detected
        before = ChosenTerms(shown.made_with.sent(source), source, target)
        now = ChosenTerms(self.now.sent(source), source, target)
        texts, translation = shown.read()
        # An answer in another language than the terms is thrown away for one without them.
        had_terms, has_terms = before.fits(detected), now.fits(detected)
        for text in self._until_cancelled(texts):
            old = before.insert(text) if had_terms else None
            new = now.insert(text) if has_terms else None
            if (old and old.text) != (new and new.text):
                self.differs = True
                break
        chosen = ChosenTerms(self.now.glossaries, source, target)
        self.missing = chosen.missing(
            self._until_cancelled(texts),
            self._until_cancelled(translation.split("\n")),
            detected,
        )

    def _until_cancelled(self, texts: Sequence[str]) -> Iterator[str]:
        for text in texts:
            if self.cancel.is_set():
                return
            yield text


class TermChanges(QObject):
    """Follow the translation of one page. A change of the glossaries sends nothing."""

    changed = Signal()

    def __init__(
        self,
        shown: Callable[[], Shown | None],
        show_missing: Callable[[tuple[MissingTerm, ...], tuple[TermGlossary, ...]], None],
        shown_changed: SignalInstance,
        glossary: GlossaryController,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._shown = shown
        self._show_missing = show_missing
        self._glossary = glossary
        self._differs = False
        # The translation, its language and the glossaries that `differs` is about.
        self._compared: tuple[object, Language | None, MadeWith] | None = None
        # Only one at a time, because every thread slows down the interface.
        self._running: _Comparison | None = None
        self._is_closed = False
        shown_changed.connect(self._update)
        glossary.changed.connect(self._update)

    @qt_property(bool, notify=changed)
    def differs(self) -> bool:
        """Whether a new translation would get another text."""
        return self._differs

    def _set_differs(self, differs: bool) -> None:
        if differs != self._differs:
            self._differs = differs
            self.changed.emit()

    @Slot()
    def _update(self) -> None:
        shown = self._shown()
        if shown is None:
            self._cancel()
            self._compared = None
            self._set_differs(False)
            return
        now = replace(shown.made_with, glossaries=self._glossary.term_glossaries)
        key = shown.identity, shown.detected, now
        last = self._compared
        if last is not None and last[0] is shown.identity and last[1:] == key[1:]:
            return
        self._compared = key
        if self._cancel():
            return
        if now == shown.made_with and shown.hinted == now.glossaries:
            # The hint came with the answer, or from the last comparison.
            self._set_differs(False)
            return
        self._running = _Comparison(shown, now, self)
        self._running.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._running.start()

    def _cancel(self) -> bool:
        """Forget a running comparison. Its end starts the next one, and nobody waits for it."""
        if self._running is None:
            return False
        self._running.cancel.set()
        return True

    def wait(self) -> None:
        """Join the thread before the app ends."""
        self._is_closed = True
        if self._cancel() and self._running is not None:
            self._running.wait()

    @Slot()
    def _finished(self) -> None:
        comparison, self._running = self._running, None
        assert comparison is not None
        comparison.wait()
        comparison.deleteLater()
        if self._is_closed:
            return
        if comparison.cancel.is_set():
            self._compared = None
            self._update()
            return
        self._set_differs(comparison.differs)
        self._show_missing(comparison.missing, comparison.now.glossaries)
