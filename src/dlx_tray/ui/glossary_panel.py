"""Choose, pause and extend the glossaries beside the languages of a text."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.services.glossary import Glossary
from dlx_tray.ui.automatic_translation import AutomaticTranslation
from dlx_tray.ui.glossary_controller import (
    GlossaryController,
    GlossaryLibrary,
    GlossarySelection,
    Use,
)
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController


class GlossaryPanel(QObject):
    """The state of the button and the list behind it. The list is read only when it opens."""

    changed = Signal()
    # A term reached its glossary, so the panel can go back to the list.
    term_added = Signal()

    def __init__(
        self,
        names: Mapping[Language, str],
        translation: TranslationController,
        glossary: GlossaryController,
        library: GlossaryLibrary,
        automatic: AutomaticTranslation,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._names = names
        self._translation = translation
        self._glossary = glossary
        self._library = library
        self._automatic = automatic
        self._error = ""
        # A glossary that this panel creates for a new term.
        self._new: Glossary | None = None
        library.added.connect(self._use_new)
        translation.languages_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        glossary.changed.connect(self.changed)
        library.changed.connect(self.changed)
        library.listed.connect(self.changed)
        automatic.changed.connect(self.changed)

    # The button

    @property
    def _use(self) -> Use:
        source, target = self._translation.languages
        return self._glossary.explain(source, target, typing=self._automatic.enabled)

    @property
    def _in_use(self) -> list[Glossary]:
        """The glossaries that count for the languages of the text."""
        source, target = self._translation.languages
        if source is Language.AUTO:
            return [item for item in self._glossary.chosen if item.target == target]
        chosen = self._glossary.chosen_for(source, target)
        return [chosen[0]] if chosen is not None else []

    @qt_property(bool, notify=changed)
    def paused(self) -> bool:
        return self._glossary.paused

    @qt_property(str, notify=changed)
    def state(self) -> str:
        """What the sign on the button says: off, none, hint or on."""
        if self._glossary.paused:
            return "off"
        if self._use is Use.UNUSED:
            return "none"
        return "on" if self._use in (Use.INSERTED, Use.INSERTED_IF_CHOSEN) else "hint"

    @qt_property(bool, notify=changed)
    def inserts(self) -> bool:
        """Whether terms go into the text, also under automatic detection."""
        return not self._glossary.paused and self._use is Use.INSERTED

    @qt_property(str, notify=changed)
    def label(self) -> str:
        if self._glossary.paused:
            return self.tr("Glossaries off")
        used = self._in_use
        if not used:
            return self.tr("Glossary")
        return (
            used[0].name
            if len(used) == 1
            else self.tr("Glossaries: {count}").format(count=len(used))
        )

    @qt_property(str, notify=changed)
    def explanation(self) -> str:
        """What happens to the terms, or why there is only a hint."""
        if self._glossary.paused:
            return self.tr("Off everywhere. The choice is kept.")
        return {
            Use.UNUSED: self.tr("No terms are used for these languages."),
            Use.INSERTED: self.tr("Terms are put into the translation."),
            Use.INSERTED_IF_CHOSEN: self.tr(
                "Terms are put in. With Auto-detect there is only a hint, "
                "because several glossaries are on."
            ),
            Use.SEVERAL: self.tr(
                "Only a hint. To put terms in, choose the language of the text or one glossary."
            ),
            Use.TYPING: self.tr(
                "While typing only a hint. To put terms in, choose the language of the text."
            ),
            Use.ANY_LANGUAGE: self.tr(
                "Only a hint. To put terms in, choose the language of the text."
            ),
            Use.UKRAINIAN: self.tr("Only a hint: DLX changes the form of Ukrainian terms."),
            Use.UNCHECKED: self.tr("Only a hint: for these languages terms are not put in."),
        }[self._use]

    # The list

    @Slot()
    def open(self) -> None:
        self._show_error("")
        if not self._library.is_busy:
            self._library.refresh()

    @qt_property(bool, notify=changed)
    def can_change(self) -> bool:
        return not self._library.is_busy

    @qt_property(str, notify=changed)
    def message(self) -> str:
        return self._error or ("" if self._library.is_busy else self._library.message)

    def _show_error(self, error: str) -> None:
        self._error = error
        self.changed.emit()

    @qt_property(bool, notify=changed)
    def detects(self) -> bool:
        return self._translation.source_language is Language.AUTO

    @qt_property(str, notify=changed)
    def heading(self) -> str:
        source, target = self._translation.languages
        if source is Language.AUTO:
            return self.tr("For translations into: {target}").format(target=self._names[target])
        text = self.tr("For {source} → {target}")
        return text.format(source=self._names[source], target=self._names[target])

    @qt_property("QVariantList", notify=changed)
    def rows(self) -> list[dict[str, object]]:
        """The glossaries that fit the languages. Those for any language come last."""
        source, target = self._translation.languages
        fitting = [
            item
            for item in self._library.glossaries
            if item.target == target
            and (source is Language.AUTO or item.source in (source, Language.AUTO))
        ]
        return [
            {
                "id": item.id,
                "name": item.name,
                "details": self._details(item, source),
                "chosen": self._glossary.is_chosen(item),
                "any_language": item.source is Language.AUTO,
            }
            for item in sorted(fitting, key=lambda item: item.source is Language.AUTO)
        ]

    def _details(self, glossary: Glossary, source: Language) -> str:
        if glossary.source is Language.AUTO:
            return self.tr("From any language, if the pair has none")
        count = self._library.sizes.get(glossary.id or 0, 0)
        if source is Language.AUTO:
            text = self.tr("{language} · terms: {count}")
            return text.format(language=self._names[glossary.source], count=count)
        return self.tr("Terms: {count}").format(count=count)

    def _find(self, glossary_id: int) -> Glossary | None:
        return next((item for item in self._library.glossaries if item.id == glossary_id), None)

    # Actions

    @Slot(bool)
    def set_paused(self, paused: bool) -> None:
        self._glossary.set_paused(paused)

    @Slot(int, bool)
    def choose(self, glossary_id: int, chosen: bool) -> None:
        glossary = self._find(glossary_id)
        if glossary is None or self._library.is_busy:
            return
        if chosen:
            self._library.load_entries(
                glossary, lambda entries: self._glossary.use((glossary, entries))
            )
        else:
            self._glossary.stop_using(glossary)

    @Slot()
    def choose_none(self) -> None:
        """Take the glossary of this pair out of use. One for any language stays."""
        source, target = self._translation.languages
        for glossary in self._glossary.chosen:
            if glossary.languages == (source, target):
                self._glossary.stop_using(glossary)

    # A new term

    @property
    def _pair(self) -> tuple[Language, Language]:
        source, target = self._translation.languages
        return self._translation.detected_source or source, target

    def _receiver(self) -> Glossary | None:
        """The glossary in use for the text, which gets a new term."""
        source, target = self._pair
        chosen = self._glossary.chosen_for(source, target)
        if chosen is not None:
            return chosen[0]
        used = self._in_use
        return used[0] if source is Language.AUTO and len(used) == 1 else None

    def _new_name(self) -> str:
        source, target = self._pair
        if source is Language.AUTO:
            return self.tr("Any language → {target}").format(target=self._names[target])
        return f"{self._names[source]} → {self._names[target]}"

    @qt_property(str, notify=changed)
    def receiver(self) -> str:
        """Where a new term goes."""
        glossary = self._receiver()
        if glossary is not None:
            return self.tr("Glossary: “{name}”").format(name=glossary.name)
        return self.tr("New glossary: “{name}”").format(name=self._new_name())

    @Slot(str, str)
    def add_term(self, source_term: str, target_term: str) -> None:
        source_term, target_term = source_term.strip(), target_term.strip()
        if not source_term or not target_term:
            self._show_error(self.tr("Enter the term and its equivalent."))
            return
        if self._library.is_busy:
            return
        self._show_error("")
        entry = GlossaryEntry(source_term, target_term)
        glossary = self._receiver()
        if glossary is not None:
            self._library.merge(glossary, (entry,), self._finish_adding)
        else:
            new = Glossary(self._new_name(), *self._pair)
            self._new = new
            self._library.save(new, (entry,), self._finish_adding)

    @Slot(object)
    def _use_new(self, selection: GlossarySelection) -> None:
        # Somebody who adds a term here wants it for this text. The explanation names every effect.
        if self._new is not None and replace(selection[0], id=None) == self._new:
            self._glossary.use(selection)
        self._new = None

    def _finish_adding(self) -> None:
        self.term_added.emit()
        self._library.refresh()
