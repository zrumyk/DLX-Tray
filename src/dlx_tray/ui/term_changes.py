"""Tell whether the shown translation would be another one with the glossaries of now."""

from __future__ import annotations

from collections.abc import Iterator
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
        self._before, self.now = before, now
        self.cancel = Event()
        self.differs = False
        self.missing: tuple[MissingTerm, ...] = ()

    def run(self) -> None:
        shown = self.shown
        source, target = shown.source_lang, shown.target_lang
        before = ChosenTerms(self._before.sent(source), source, target)
        now = ChosenTerms(self.now.sent(source), source, target)
        texts = [segment.text for segment in chunker.paragraphs(shown.source_text)]
        # An answer in another language than the terms is thrown away for one without them.
        had_terms, has_terms = before.fits(self._detected), now.fits(self._detected)
        for text in self._until_cancelled(texts):
            old = before.insert(text) if had_terms else None
            new = now.insert(text) if has_terms else None
            if (old and old.text) != (new and new.text):
                self.differs = True
                break
        chosen = ChosenTerms(self.now.glossaries, source, target)
        self.missing = chosen.missing(
            self._until_cancelled(texts), shown.target_text, self._detected
        )

    def _until_cancelled(self, texts: list[str]) -> Iterator[str]:
        for text in texts:
            if self.cancel.is_set():
                return
            yield text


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
        # The translation, its language and the glossaries that `differs` is about.
        self._compared: tuple[Translation, Language | None, MadeWith] | None = None
        self._running: _Comparison | None = None
        # Also the ones whose result nobody waits for.
        self._threads: set[_Comparison] = set()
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
            self._stop()
            self._compared = None
            self._set_differs(False)
            return
        now = replace(made_with, glossaries=self._glossary.term_glossaries)
        detected = self._translation.detected_for(self._source)
        last = self._compared
        if last is not None and last[0] is shown and last[1:] == (detected, now):
            return
        self._compared = shown, detected, now
        self._stop()
        hinted = self._translation.hinted_glossaries(self._source)
        if now == made_with and hinted == now.glossaries:
            # The hint came with the answer, or from the last comparison.
            self._set_differs(False)
            return
        self._running = comparison = _Comparison(shown, detected, made_with, now, self)
        self._threads.add(comparison)
        comparison.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        comparison.start()

    def _stop(self) -> None:
        """Forget the running comparison. The interface never waits for its end."""
        if self._running is not None:
            self._running.cancel.set()
            self._running = None

    def wait(self) -> None:
        """Join every thread before the app ends."""
        self._stop()
        for thread in self._threads:
            thread.wait()

    @Slot()
    def _finished(self) -> None:
        for comparison in [thread for thread in self._threads if thread.isFinished()]:
            self._threads.discard(comparison)
            comparison.wait()
            comparison.deleteLater()
            if comparison is self._running:
                self._running = None
                self._set_differs(comparison.differs)
                self._translation.set_missing_terms(
                    self._source, comparison.missing, comparison.now.glossaries
                )
