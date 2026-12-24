"""Tell whether the shown translation would be another one with the glossaries of now."""

from __future__ import annotations

from dataclasses import replace
from threading import Event

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QTextDocument

from dlx_tray.core import chunker
from dlx_tray.core.glossary_terms import ChosenTerms
from dlx_tray.core.models import Language, MissingTerm
from dlx_tray.services.history import Translation
from dlx_tray.ui.glossary_controller import GlossaryController
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import MadeWith, TranslationController


class _Comparison(QThread):
    """The search for many terms in a long text takes too long for the thread of the interface."""

    def __init__(
        self,
        shown: Translation,
        detected: Language | None,
        before: MadeWith,
        now: MadeWith,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.shown = shown
        self._detected = detected
        self._before, self._now = before, now
        self.cancel = Event()
        self.differs = False
        self.missing: tuple[MissingTerm, ...] = ()

    def run(self) -> None:
        shown = self.shown
        source, target = shown.source_lang, shown.target_lang
        before = ChosenTerms(self._before.sent(source), source, target)
        now = ChosenTerms(self._now.sent(source), source, target)
        texts = [segment.text for segment in chunker.paragraphs(shown.source_text)]
        for text in texts:
            if self.cancel.is_set():
                return
            old, new = before.insert(text), now.insert(text)
            if (old and old.text) != (new and new.text):
                self.differs = True
                break
        chosen = ChosenTerms(self._now.glossaries, source, target)
        self.missing = chosen.missing(texts, shown.target_text, self._detected)


class TermChanges(QObject):
    """Follow the translation of one document. A change of the glossaries sends nothing."""

    changed = Signal()

    def __init__(
        self,
        source: QTextDocument,
        translation: TranslationController,
        glossary: GlossaryController,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._translation = translation
        self._glossary = glossary
        self._differs = False
        # The translation and the glossaries that `differs` is about.
        self._compared: tuple[Translation, MadeWith] | None = None
        self._running: _Comparison | None = None
        translation.state_changed.connect(self._update)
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
        shown = self._translation.present(self._source)
        made_with = self._translation.made_with(self._source)
        if shown is None or made_with is None:
            self.stop()
            self._compared = None
            self._set_differs(False)
            return
        now = replace(made_with, glossaries=self._glossary.term_glossaries)
        last = self._compared
        if last is not None and last[0] is shown and last[1] == now:
            return
        self._compared = shown, now
        self.stop()
        if (last is None or last[0] is not shown) and now == made_with:
            # Made just now, and the hint came with the answer.
            self._set_differs(False)
            return
        detected = self._translation.detected_for(self._source)
        self._running = _Comparison(shown, detected, made_with, now, self)
        self._running.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._running.start()

    def stop(self) -> None:
        """Forget a running comparison. It looks at the event after each paragraph."""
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
        if self._translation.present(self._source) is comparison.shown:
            self._set_differs(comparison.differs)
            self._translation.set_missing_terms(self._source, comparison.missing)
