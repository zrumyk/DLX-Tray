"""Review the terms that Cloud AI found before a translation uses them."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.contracts.cloud_v1 import ExtractedTerm, ExtractTermsResponse
from dlx_tray.contracts.glossary_match import canonical_term
from dlx_tray.core.models import (
    MAX_DOCUMENT_BRIEF_CHARS,
    GlossaryEntry,
    Language,
    normalize_document_brief,
)
from dlx_tray.services.glossary import Glossary
from dlx_tray.ui.glossaries_page import GlossariesPage
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.term_model import TermModel

type _Translate = Callable[[tuple[GlossaryEntry, ...], str], None]


def _unique(candidates: list[ExtractedTerm]) -> list[ExtractedTerm]:
    unique: dict[str, ExtractedTerm] = {}
    for term in candidates:
        key = canonical_term(term.source_term)
        previous = unique.get(key)
        if previous is None or previous.count < term.count:
            unique[key] = term
    return list(unique.values())


class TermReview(QObject):
    changed = Signal()
    closed = Signal()

    def __init__(
        self,
        response: ExtractTermsResponse,
        source: Language,
        target: Language,
        glossaries: GlossariesPage,
        translate: _Translate,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._languages = source, target
        self._page = glossaries
        self._translate = translate
        self._brief = response.document_brief
        self._terms = TermModel((), self)
        self._terms.show_candidates(_unique(response.terms))
        self._has_candidates = bool(response.terms)
        self._error = ""
        # The reviewed terms while the user chooses a glossary for them.
        self._reviewed: tuple[GlossaryEntry, ...] = ()
        self._merging = False
        glossaries.library.changed.connect(self._library_changed)
        glossaries.library.listed.connect(self.changed)

    @qt_property(str)
    def brief(self) -> str:
        return self._brief

    @qt_property(QObject)
    def terms(self) -> QObject:
        return self._terms

    @qt_property(bool)
    def has_candidates(self) -> bool:
        return self._has_candidates

    @qt_property(str, notify=changed)
    def error(self) -> str:
        return self._error

    def _show_error(self, message: str) -> None:
        self._error = message
        self.changed.emit()

    def _entries(self) -> tuple[GlossaryEntry, ...] | None:
        try:
            entries = self._terms.entries()
        except ValueError:
            self._show_error(
                self.tr("Enter unique source terms, nonempty equivalents, and integer priorities.")
            )
            return None
        self._show_error("")
        return entries

    @Slot(str)
    def translate(self, brief: str) -> None:
        try:
            document_brief = normalize_document_brief(brief)
        except ValueError:
            self._show_error(
                self.tr("The document brief can contain up to {count} characters.").format(
                    count=MAX_DOCUMENT_BRIEF_CHARS
                )
            )
            return
        entries = self._entries()
        if entries is not None:
            # The owner closes the review when the translation can start.
            self._translate(entries, document_brief)

    @Slot()
    def cancel(self) -> None:
        if self._reviewed:
            self.stop_saving()
        else:
            self.closed.emit()

    # Saving to a glossary

    @qt_property(bool, notify=changed)
    def saving(self) -> bool:
        """Whether the user chooses a glossary for the reviewed terms."""
        return bool(self._reviewed)

    @Slot()
    def start_saving(self) -> None:
        self._reviewed = self._entries() or ()
        if self._reviewed and self._page.can_create:
            self._page.library.refresh(self._page.active_id)
        self.changed.emit()

    @Slot()
    def stop_saving(self) -> None:
        if self._page.can_create:
            self._finish_saving()

    def _finish_saving(self) -> None:
        self._reviewed = ()
        self._show_error("")

    def _matching(self) -> list[Glossary]:
        return [g for g in self._page.library.glossaries if g.supports(*self._languages)]

    @qt_property("QVariantList", notify=changed)
    def glossaries(self) -> list[dict[str, str]]:
        """The saved glossaries for these languages."""
        return [{"code": str(glossary.id), "name": glossary.name} for glossary in self._matching()]

    @qt_property(bool, notify=changed)
    def can_save(self) -> bool:
        return self._page.can_create

    @Slot()
    def _library_changed(self) -> None:
        library = self._page.library
        if self._merging and not library.is_busy:
            # A successful merge has no message and reports through its callback.
            self._merging = False
            self._error = library.message
        self.changed.emit()

    @Slot(str)
    def merge(self, glossary_id: str) -> None:
        glossary = next((g for g in self._matching() if str(g.id) == glossary_id), None)
        if glossary is None or not self._reviewed or not self.can_save:
            return

        def merged() -> None:
            self._finish_saving()
            self._page.library.refresh(glossary.id)

        self._merging = True
        self._page.library.merge(glossary, self._reviewed, merged)

    @Slot()
    def save_as_new(self) -> None:
        if self._reviewed and self.can_save:
            glossary = Glossary("", *self._languages)
            self._page.create_with(glossary, self._reviewed, self._finish_saving)
