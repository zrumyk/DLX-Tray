"""Choose, pause and extend the glossaries beside the languages of a text."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.services.glossary import Glossary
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
    # Other glossaries fit. A new choice alone keeps the rows, and with them the focus.
    rows_changed = Signal()
    # A term reached its glossary, so the panel can go back to the list.
    term_added = Signal()

    def __init__(
        self,
        names: Mapping[Language, str],
        translation: TranslationController,
        glossary: GlossaryController,
        library: GlossaryLibrary,
        is_typing: Callable[[], bool],
        languages: Callable[[], tuple[Language, Language]],
        detected: Callable[[], Language | None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._names = names
        self._translation = translation
        self._glossary = glossary
        self._library = library
        self._is_typing = is_typing
        # Those of the open page. An image has its own source language.
        self._languages = languages
        self._detected = detected
        self._error = ""
        # A glossary that this panel creates for a new term.
        self._new: Glossary | None = None
        library.added.connect(self._use_new)
        translation.languages_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        glossary.changed.connect(self.changed)
        library.changed.connect(self.changed)
        library.listed.connect(self.changed)
        self._rows: list[dict[str, object]] = []
        self.changed.connect(self._update_rows)

    # The button

    @property
    def _use(self) -> Use:
        source, target = self._languages()
        return self._glossary.explain(source, target, typing=self._is_typing())

    @property
    def _in_use(self) -> list[Glossary]:
        """The glossaries that count for the languages of the text."""
        source, target = self._languages()
        if source is Language.AUTO and not self._translation.ai_mode:
            return self._glossary.chosen_into(target)
        chosen = self._glossary.chosen_for(source, target)
        return [chosen[0]] if chosen is not None else []

    @property
    def _reaches_ai(self) -> bool:
        """Whether AI gets terms. It takes one glossary for the chosen pair of languages."""
        return bool(self._glossary.terms(*self._languages()))

    @qt_property(bool, notify=changed)
    def paused(self) -> bool:
        return self._glossary.paused

    @qt_property(str, notify=changed)
    def state(self) -> str:
        """What the sign on the button says: off, none, hint or on."""
        if self._glossary.paused:
            return "off"
        if self._translation.ai_mode:
            return "on" if self._reaches_ai else "none"
        if self._use in (Use.UNUSED, Use.EMPTY):
            return "none"
        if not self._translation.gives_terms:
            return "hint"
        return "on" if self._use in (Use.INSERTED, Use.INSERTED_IF_CHOSEN) else "hint"

    @qt_property(bool, notify=changed)
    def inserts(self) -> bool:
        """Whether terms go into the text, also under automatic detection."""
        if self._translation.ai_mode:
            return self.state == "on"
        return self.state == "on" and self._use is Use.INSERTED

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
    def spoken(self) -> str:
        """The name of the button for a screen reader."""
        used = self._in_use
        if self._glossary.paused or len(used) > 1:
            return self.label
        if not used:
            return self.tr("Glossary: none in use")
        return self.tr("Glossary: {name}").format(name=used[0].name)

    @qt_property(str, notify=changed)
    def explanation(self) -> str:
        """What happens to the terms, or why there is only a hint."""
        if self._glossary.paused:
            return self.tr("Off everywhere. The choice is kept.")
        use = self._use
        if self._translation.ai_mode:
            if self._reaches_ai:
                return self.tr("AI uses these terms in the right form.")
            if self._languages()[0] is Language.AUTO and use not in (Use.UNUSED, Use.EMPTY):
                return self.tr("To give AI these terms, choose the language of the text.")
        if use not in (Use.UNUSED, Use.EMPTY) and not self._translation.gives_terms:
            return self.tr("Only a hint: the official DeepL API gets no terms.")
        return {
            Use.UNUSED: self.tr("No terms are used for these languages."),
            Use.EMPTY: self.tr("The glossary has no terms yet."),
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
        }[use]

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
        return self._languages()[0] is Language.AUTO

    @qt_property(str, notify=changed)
    def heading(self) -> str:
        source, target = self._languages()
        if source is Language.AUTO:
            return self.tr("For translations into: {target}").format(target=self._names[target])
        text = self.tr("For {source} → {target}")
        return text.format(source=self._names[source], target=self._names[target])

    @qt_property("QVariantList", notify=rows_changed)
    def rows(self) -> list[dict[str, object]]:
        """The glossaries that fit the languages. Those for any language come last."""
        return self._rows

    @qt_property("QVariantList", notify=changed)
    def chosen(self) -> list[int]:
        """The numbers of the glossaries in use."""
        return [glossary.id for glossary in self._glossary.chosen if glossary.id is not None]

    @Slot()
    def _update_rows(self) -> None:
        rows = self._fitting_rows()
        if rows != self._rows:
            self._rows = rows
            self.rows_changed.emit()

    def _fitting_rows(self) -> list[dict[str, object]]:
        source, target = self._languages()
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
        source, target = self._languages()
        for glossary in self._glossary.chosen:
            if glossary.languages == (source, target):
                self._glossary.stop_using(glossary)

    # A new term

    @property
    def _pair(self) -> tuple[Language, Language]:
        source, target = self._languages()
        return self._detected() or source, target

    def _receiver(self) -> Glossary | None:
        """The glossary in use for the text, or an old one of this panel, gets a new term."""
        source, target = self._pair
        chosen = self._glossary.chosen_pair(source, target)
        chosen = chosen or self._glossary.chosen_for(source, target)
        if chosen is not None:
            return chosen[0]
        used = self._in_use
        if source is Language.AUTO and len(used) == 1:
            return used[0]
        return next(
            (
                item
                for item in self._library.glossaries
                if item.languages == self._pair and item.name == self._new_name()
            ),
            None,
        )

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

    @qt_property(str, notify=changed)
    def receiver_note(self) -> str:
        """What the use of another glossary would end."""
        glossary = self._receiver() or Glossary(self._new_name(), *self._pair)
        if self._glossary.is_chosen(glossary) and self._library.sizes.get(glossary.id or 0):
            return ""
        other = self._glossary.ends_insertion((glossary, (GlossaryEntry("a", "a"),)))
        if not other:
            return ""
        text = self.tr("Together with “{name}”, Auto-detect would then only hint at terms.")
        return text.format(name=other)

    @qt_property(str, notify=changed)
    def term_label(self) -> str:
        source = self._pair[0]
        if source is Language.AUTO:
            return self.tr("Term")
        return self.tr("Term · {language}").format(language=self._names[source])

    @qt_property(str, notify=changed)
    def equivalent_label(self) -> str:
        return self.tr("Equivalent · {language}").format(language=self._names[self._pair[1]])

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
        if glossary is not None and self._glossary.is_chosen(glossary):
            self._library.merge(glossary, (entry,), self._finish_adding)
        elif glossary is not None:
            self._library.merge(glossary, (entry,), lambda: self._use_old(glossary))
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

    def _use_old(self, glossary: Glossary) -> None:
        def use(entries: tuple[GlossaryEntry, ...]) -> None:
            self._glossary.use((glossary, entries))
            self._finish_adding()

        self._library.load_entries(glossary, use)

    def _finish_adding(self) -> None:
        self.term_added.emit()
        self._library.refresh()
