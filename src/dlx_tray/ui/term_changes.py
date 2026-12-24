"""Tell whether the shown translation would be another one with the glossaries of now."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from threading import Event

from PySide6.QtCore import QObject, Qt, QThread, Signal, SignalInstance, Slot

from dlx_tray.core.glossary_terms import ChosenTerms
from dlx_tray.core.models import Language, MissingTerm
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
    # The parts of the source and the whole translation. A thread asks for them.
    read: Callable[[], tuple[Sequence[str], str]]


class _Comparison(QThread):
    """The search for many terms in a long text takes too long for the thread of the interface."""

    def __init__(self, shown: Shown, now: MadeWith, parent: QObject) -> None:
        super().__init__(parent)
        self.shown = shown
        self._now = now
        self.cancel = Event()
        self.differs = False
        self.missing: tuple[MissingTerm, ...] = ()

    def run(self) -> None:
        shown = self.shown
        source, target = shown.source, shown.target
        before = ChosenTerms(shown.made_with.sent(source), source, target)
        now = ChosenTerms(self._now.sent(source), source, target)
        texts, translation = shown.read()
        for text in texts:
            if self.cancel.is_set():
                return
            old, new = before.insert(text), now.insert(text)
            if (old and old.text) != (new and new.text):
                self.differs = True
                break
        chosen = ChosenTerms(self._now.glossaries, source, target)
        self.missing = chosen.missing(texts, translation, shown.detected)


class TermChanges(QObject):
    """Follow the translation of one page. A change of the glossaries sends nothing."""

    changed = Signal()

    def __init__(
        self,
        shown: Callable[[], Shown | None],
        show_missing: Callable[[tuple[MissingTerm, ...]], None],
        shown_changed: SignalInstance,
        glossary: GlossaryController,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._shown = shown
        self._show_missing = show_missing
        self._glossary = glossary
        self._differs = False
        # The translation and the glossaries that `differs` is about.
        self._compared: tuple[object, MadeWith] | None = None
        self._running: _Comparison | None = None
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
            self.stop()
            self._compared = None
            self._set_differs(False)
            return
        now = replace(shown.made_with, glossaries=self._glossary.term_glossaries)
        last = self._compared
        if last is not None and last[0] is shown.identity and last[1] == now:
            return
        self._compared = shown.identity, now
        self.stop()
        if (last is None or last[0] is not shown.identity) and now == shown.made_with:
            # Made just now, and the hint came with the answer.
            self._set_differs(False)
            return
        self._running = _Comparison(shown, now, self)
        self._running.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._running.start()

    def stop(self) -> None:
        """Forget a running comparison. It looks at the event after each part."""
        running, self._running = self._running, None
        if running is not None:
            running.cancel.set()
            running.wait()
            running.deleteLater()

    @Slot()
    def _finished(self) -> None:
        # The signal of a forgotten comparison can still arrive.
        comparison = self._running
        if comparison is None or not comparison.isFinished():
            return
        self._running = None
        comparison.wait()
        comparison.deleteLater()
        shown = self._shown()
        if shown is not None and shown.identity is comparison.shown.identity:
            self._set_differs(comparison.differs)
            self._show_missing(comparison.missing)
