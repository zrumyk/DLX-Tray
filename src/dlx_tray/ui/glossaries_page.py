"""Values and actions of the QML glossaries page."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from enum import IntEnum
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QUrl,
    Signal,
    Slot,
)

from dlx_tray.core.glossary_terms import inserting_sources
from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.services.glossary import Glossary
from dlx_tray.ui.glossary_controller import GlossaryController, GlossaryLibrary
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.term_model import TermModel
from dlx_tray.ui.translation_controller import TranslationController

type _Save = Callable[[Glossary, tuple[GlossaryEntry, ...]], None]


class _Role(IntEnum):
    NAME = Qt.ItemDataRole.UserRole
    LANGUAGES = Qt.ItemDataRole.UserRole + 1
    IN_USE = Qt.ItemDataRole.UserRole + 2
    # How many terms it has.
    SIZE = Qt.ItemDataRole.UserRole + 3
    # The name of the glossary that this one would replace.
    REPLACES = Qt.ItemDataRole.UserRole + 4


class GlossaryModel(QAbstractListModel):
    def __init__(
        self, names: dict[Language, str], glossary: GlossaryController, parent: QObject
    ) -> None:
        super().__init__(parent)
        self._names = names | {Language.AUTO: self.tr("Any language")}
        self._glossary = glossary
        self._sizes: dict[int, int] = {}
        self.glossaries: tuple[Glossary, ...] = ()

    def replace(self, glossaries: tuple[Glossary, ...], sizes: dict[int, int]) -> None:
        self.beginResetModel()
        self._sizes = sizes
        self.glossaries = glossaries
        self.endResetModel()

    @Slot()
    def update_use(self) -> None:
        if self.glossaries:
            last = self.index(len(self.glossaries) - 1)
            self.dataChanged.emit(self.index(0), last, [_Role.IN_USE, _Role.REPLACES])

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.glossaries)

    def roleNames(self) -> dict[int, QByteArray]:
        return {role.value: QByteArray(role.name.lower().encode()) for role in _Role}

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> str | bool | int | None:
        if not index.isValid():
            return None
        glossary = self.glossaries[index.row()]
        if role == _Role.NAME:
            return glossary.name
        if role == _Role.IN_USE:
            return self._glossary.is_chosen(glossary)
        if role == _Role.SIZE:
            return self._sizes.get(glossary.id or 0, 0)
        if role == _Role.REPLACES:
            return self._glossary.replaced_by(glossary)
        return self.languages(glossary) if role == _Role.LANGUAGES else None

    def languages(self, glossary: Glossary) -> str:
        return f"{self._names[glossary.source]} → {self._names[glossary.target]}"


class GlossaryEditor(QObject):
    """The details of one glossary while the user edits them.

    The editor stays open until they are saved, so a failure loses nothing.
    """

    error_changed = Signal()
    cancelled = Signal()

    def __init__(
        self,
        glossary: Glossary,
        entries: tuple[GlossaryEntry, ...],
        save: _Save,
        parent: QObject,
        *,
        metadata_only: bool = False,
        adds: bool = False,
    ) -> None:
        super().__init__(parent)
        self._glossary = glossary
        self._save = save
        self._adds = adds
        self._metadata_only = metadata_only
        self._terms = TermModel(entries, self)
        self._error = ""

    @qt_property(str)
    def name(self) -> str:
        return self._glossary.name

    @qt_property(str)
    def description(self) -> str:
        return self._glossary.description

    @qt_property(str)
    def source(self) -> str:
        return self._glossary.source.value

    @qt_property(str)
    def target(self) -> str:
        return self._glossary.target.value

    @qt_property(bool)
    def has_terms(self) -> bool:
        """An imported file brings its own terms."""
        return not self._metadata_only

    @qt_property(bool)
    def adds(self) -> bool:
        """Whether the user wants to add a term, so the editor begins with an empty one."""
        return self._adds

    @qt_property(QObject)
    def terms(self) -> QObject:
        return self._terms

    @qt_property(str, notify=error_changed)
    def error(self) -> str:
        return self._error

    def show_error(self, message: str) -> None:
        self._error = message
        self.error_changed.emit()

    @Slot(str, str, str, str)
    def save(self, name: str, description: str, source: str, target: str) -> None:
        if not name.strip():
            self.show_error(self.tr("Enter a glossary name."))
            return
        try:
            entries = self._terms.entries()
        except ValueError:
            self.show_error(
                self.tr("Enter unique source terms, nonempty equivalents, and integer priorities.")
            )
            return
        glossary = replace(
            self._glossary,
            name=name.strip(),
            source=Language(source),
            target=Language(target),
            description=description,
        )
        self.show_error("")
        self._save(glossary, entries)

    @Slot()
    def cancel(self) -> None:
        self.cancelled.emit()


class GlossariesPage(QObject):
    changed = Signal()
    selection_changed = Signal()
    # Another glossary is selected or in use.
    usage_changed = Signal()
    editor_changed = Signal()
    # The name of the glossary to delete.
    delete_requested = Signal(str)

    def __init__(
        self,
        path: Path,
        names: dict[Language, str],
        operations: Operations,
        translation: TranslationController,
        glossary: GlossaryController,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self._translation = translation
        self._visited = False
        # The switches that the library has no time for yet, and the one whose terms it reads.
        self._wanted: dict[int, bool] = {}
        self._adding: int | None = None
        # Whether the list has been read, so an empty one is really empty.
        self._listed = False
        self._glossary = glossary
        self.library = GlossaryLibrary(path, self)
        self._model = GlossaryModel(names, glossary, self)
        self._terms = TermModel((), self)
        self._visible = False
        self._row = -1
        # The terms of the selected glossary, or None until they are loaded.
        self._entries: tuple[GlossaryEntry, ...] | None = None
        # The glossary whose terms were requested.
        self._loaded: Glossary | None = None
        self._loading = False
        self._editor: GlossaryEditor | None = None
        self._saving = False
        self._saved: Callable[[], None] | None = None
        self.library.changed.connect(self._finish_saving)
        self.library.changed.connect(self.changed)
        self.library.listed.connect(self._show_glossaries)
        self.library.glossary_changed.connect(glossary.update_saved)
        self.library.added.connect(glossary.adopt)
        # The library announces its state before it hands over a result.
        self.library.changed.connect(self._load_entries, Qt.ConnectionType.QueuedConnection)
        self.library.changed.connect(self._toggle_wanted, Qt.ConnectionType.QueuedConnection)
        glossary.changed.connect(self.changed)
        glossary.changed.connect(self.usage_changed)
        glossary.changed.connect(self._model.update_use)
        self.selection_changed.connect(self.usage_changed)
        translation.languages_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        translation.status_changed.connect(self.usage_changed)
        operations.busy_changed.connect(self.changed)

    @Slot(bool)
    def show(self, visible: bool) -> None:
        self._visible = visible
        if visible and not self.library.is_busy:
            # Before the first visit only the panel beside a text has read the list.
            selected = self._selected() if self._visited else None
            self._visited = True
            self.library.refresh(selected.id if selected is not None else self.active_id)

    # List

    @qt_property(QObject)
    def model(self) -> QObject:
        return self._model

    @qt_property(str, notify=changed)
    def message(self) -> str:
        if self.library.is_busy and self._loading:
            return ""
        return self.library.message

    @qt_property(bool, notify=changed)
    def is_empty(self) -> bool:
        failed = bool(self.library.message) and not self.library.is_busy
        return self._listed and not self._model.glossaries and not failed

    @Slot(int)
    def _show_glossaries(self, row: int) -> None:
        self._model.replace(self.library.glossaries, self.library.sizes)
        self._listed = True
        self._loaded = None
        self._row = -1
        self._select(row)

    def _selected(self) -> Glossary | None:
        return self._model.glossaries[self._row] if self._row >= 0 else None

    @qt_property(int, notify=selection_changed)
    def row(self) -> int:
        return self._row

    @Slot(int)
    def select(self, row: int) -> None:
        if 0 <= row < len(self._model.glossaries) and row != self._row:
            self._select(row)

    def _select(self, row: int) -> None:
        self._row = row
        selected = self._selected()
        self.library.selected_id = selected.id if selected is not None else None
        self._entries = None
        self._loaded = None
        self._terms.replace(())
        self.selection_changed.emit()
        self.changed.emit()
        self._load_entries()

    @Slot()
    def _load_entries(self) -> None:
        if self.library.is_busy:
            return
        self._loading = False
        glossary = self._selected()
        # A failed load must not start again by itself.
        if glossary is None or self._loaded is glossary:
            return
        self._loaded = glossary
        self._loading = True

        def loaded(entries: tuple[GlossaryEntry, ...]) -> None:
            self._loading = False
            if self._selected() is glossary:
                self._entries = entries
                self._terms.replace(entries)
                self.selection_changed.emit()
            self.changed.emit()

        self.library.load_entries(glossary, loaded)

    # Selected glossary

    @qt_property(str, notify=selection_changed)
    def name(self) -> str:
        glossary = self._selected()
        return glossary.name if glossary is not None else ""

    @qt_property(str, notify=selection_changed)
    def details(self) -> str:
        glossary = self._selected()
        if glossary is None:
            return ""
        languages = self._model.languages(glossary)
        if self._entries is None:
            return languages
        count = self.tr("Terms: {count}").format(count=len(self._entries))
        return f"{languages} · {count}"

    @qt_property(str, notify=selection_changed)
    def description(self) -> str:
        glossary = self._selected()
        return glossary.description if glossary is not None else ""

    @qt_property(QObject)
    def terms(self) -> QObject:
        return self._terms

    # Actions

    @qt_property(bool, notify=changed)
    def can_create(self) -> bool:
        return not self._operations.is_busy and not self.library.is_busy

    @qt_property(bool, notify=changed)
    def can_change(self) -> bool:
        return self.can_create and self._selected() is not None

    @qt_property(bool, notify=changed)
    def can_use(self) -> bool:
        return self.can_change and self._entries is not None

    @property
    def active_id(self) -> int | None:
        """The glossary to show first: one in use, if possible for the present languages."""
        source, target = self._translation.languages
        chosen = self._glossary.chosen_for(source, target)
        if chosen is not None:
            return chosen[0].id
        used = sorted(self._glossary.chosen, key=lambda item: item.target != target)
        return used[0].id if used else None

    @Slot()
    def use(self) -> None:
        glossary = self._selected()
        if self.can_use and glossary is not None and self._entries is not None:
            self._glossary.use((glossary, self._entries))

    @Slot()
    def stop_using(self) -> None:
        glossary = self._selected()
        if self.can_change and glossary is not None:
            self._glossary.stop_using(glossary)

    # How the selected glossary is used

    @qt_property(bool, notify=usage_changed)
    def is_used(self) -> bool:
        glossary = self._selected()
        return glossary is not None and self._glossary.is_chosen(glossary)

    @qt_property(bool, notify=usage_changed)
    def paused(self) -> bool:
        """Whether all glossaries are off."""
        return self._glossary.paused

    @Slot(bool)
    def set_paused(self, paused: bool) -> None:
        self._glossary.set_paused(paused)

    @qt_property(str, notify=usage_changed)
    def usage_kind(self) -> str:
        """What the sign beside the usage says: `on`, `hint`, `off`, `asks` or `unused`."""
        glossary = self._selected()
        if glossary is None or self._entries is None:
            return "unused"
        if self.is_used:
            if self._glossary.paused:
                return "off"
            inserting = inserting_sources(glossary.target)
            inserts = glossary.source in inserting or (
                glossary.source is Language.AUTO and bool(inserting)
            )
            return "on" if inserts and self._entries and self._translation.gives_terms else "hint"
        replaces = self._glossary.replaced_by(glossary)
        if not replaces and self._glossary.ends_insertion((glossary, self._entries)):
            return "asks"
        return "unused"

    @qt_property(str, notify=usage_changed)
    def usage_action(self) -> str:
        """The button beside the usage, or nothing."""
        glossary, kind = self._selected(), self.usage_kind
        if glossary is None:
            return ""
        if self._glossary.paused:
            # While everything is off the choice can only be read.
            return self.tr("Turn on") if self.is_used else ""
        if self.is_used:
            return ""
        if kind == "asks":
            return self.tr("Use anyway")
        return self.tr("Replace") if self._glossary.replaced_by(glossary) else self.tr("Use")

    @Slot()
    def act(self) -> None:
        """Do what the button beside the usage says."""
        if self._glossary.paused:
            self._glossary.set_paused(False)
        else:
            self.use()

    @Slot(int)
    def toggle(self, row: int) -> None:
        """Use a glossary of the list, or stop using it."""
        if self._glossary.paused or not 0 <= row < len(self._model.glossaries):
            return
        glossary = self._model.glossaries[row]
        assert glossary.id is not None
        self._wanted[glossary.id] = not self._wanted.get(
            glossary.id, self._glossary.is_chosen(glossary)
        )
        self._toggle_wanted()

    @Slot()
    def _toggle_wanted(self) -> None:
        """Do one after another what the user wanted while the library was busy."""
        if self.library.is_busy:
            return
        if self._adding is not None:
            # Its terms could not be read. The library shows why, and nothing tries again by itself.
            self._wanted.pop(self._adding, None)
            self._adding = None
        if self._glossary.paused:
            self._wanted.clear()
        listed = {glossary.id: glossary for glossary in self._model.glossaries}
        while self._wanted:
            glossary_id, use = next(iter(self._wanted.items()))
            glossary = listed.get(glossary_id)
            if glossary is not None and use and not self._glossary.is_chosen(glossary):
                self._adding = glossary_id
                self.library.load_entries(
                    glossary, lambda entries, glossary=glossary: self._add(glossary, entries)
                )
                return
            del self._wanted[glossary_id]
            if glossary is not None and not use and self._glossary.is_chosen(glossary):
                self._glossary.stop_using(glossary)

    def _add(self, glossary: Glossary, entries: tuple[GlossaryEntry, ...]) -> None:
        self._adding = None
        # The switch can be off again, or all glossaries.
        wanted = glossary.id is not None and self._wanted.pop(glossary.id, False)
        if wanted and not self._glossary.paused:
            self._glossary.use((glossary, entries))

    @property
    def _is_empty(self) -> bool:
        # While the entries are loading nothing is known.
        return self._entries is not None and not self._entries

    @qt_property(str, notify=usage_changed)
    def usage(self) -> str:
        if not self.is_used:
            return self.tr("Not used")
        if self._glossary.paused:
            return self.tr("Glossaries are off")
        glossary = self._selected()
        assert glossary is not None
        if self._is_empty:
            return self.tr("No terms yet")
        if not self._translation.gives_terms:
            return self.tr("Used as a hint")
        inserting = inserting_sources(glossary.target)
        if glossary.source in inserting or (glossary.source is Language.AUTO and inserting):
            return self.tr("Used for translation")
        return self.tr("Used as a hint")

    @qt_property(str, notify=usage_changed)
    def usage_details(self) -> str:
        glossary = self._selected()
        if glossary is None:
            return ""
        if not self.is_used:
            if other := self._glossary.replaced_by(glossary):
                text = self.tr(
                    "“{name}” is in use for these languages. This glossary would replace it."
                )
                return text.format(name=other)
            if self._entries is not None and (
                other := self._glossary.ends_insertion((glossary, self._entries))
            ):
                text = self.tr(
                    "Together with “{name}”, Auto-detect would only hint at terms "
                    "and not put them into the text."
                )
                return text.format(name=other)
            return self.tr("Its terms have no effect on translations yet.")
        if self._glossary.paused:
            return self.tr("They are off everywhere. The choice is kept.")
        if self._is_empty:
            return self.tr("Add terms, and they will be used at once.")
        if not self._translation.gives_terms:
            return self.tr("The official DeepL API gets no terms, so there is only a hint.")
        inserting = inserting_sources(glossary.target)
        if glossary.source in inserting:
            return self.tr(
                "Terms are put into the text. "
                "If one is not used, a hint appears under the translation."
            )
        if glossary.source is Language.UK:
            return self.tr(
                "Terms from Ukrainian are not put into the text, because DLX changes their form. "
                "A hint appears under the translation."
            )
        if glossary.source is Language.AUTO and inserting == (Language.EN, Language.DE):
            return self.tr(
                "Terms from English and German are put into the text. Other languages get a hint."
            )
        if glossary.source is Language.AUTO and inserting == (Language.EN,):
            return self.tr("Terms from English are put into the text. Other languages get a hint.")
        if glossary.source is Language.AUTO and inserting == (Language.DE,):
            return self.tr("Terms from German are put into the text. Other languages get a hint.")
        return self.tr(
            "Terms are not put into the text for these languages. "
            "A hint appears under the translation."
        )

    @qt_property(QObject, notify=editor_changed)
    def editor(self) -> QObject | None:
        return self._editor

    def _edit(
        self,
        glossary: Glossary,
        entries: tuple[GlossaryEntry, ...],
        save: _Save,
        *,
        metadata_only: bool = False,
        adds: bool = False,
        saved: Callable[[], None] | None = None,
    ) -> None:
        def save_when_idle(updated: Glossary, terms: tuple[GlossaryEntry, ...]) -> None:
            if self.can_create:
                self._saving = True
                save(updated, terms)

        self._saved = saved
        self._editor = GlossaryEditor(
            glossary, entries, save_when_idle, self, metadata_only=metadata_only, adds=adds
        )
        self._editor.cancelled.connect(self._cancel_editing)
        self.editor_changed.emit()

    @Slot()
    def _finish_saving(self) -> None:
        if not self._saving or self.library.is_busy:
            return
        self._saving = False
        if self.library.message and self._editor is not None:
            self._editor.show_error(self.library.message)
        else:
            saved = self._saved
            self._close_editor()
            if saved is not None:
                saved()

    @Slot()
    def _cancel_editing(self) -> None:
        if not self._saving:
            self._close_editor()

    def _close_editor(self) -> None:
        editor, self._editor = self._editor, None
        self.editor_changed.emit()
        if editor is not None:
            editor.deleteLater()

    @Slot()
    def create(self) -> None:
        if self.can_create:
            self._edit(Glossary("", *self._translation.languages), (), self.library.save)

    def create_with(
        self, glossary: Glossary, entries: tuple[GlossaryEntry, ...], saved: Callable[[], None]
    ) -> None:
        """Edit a new glossary that already has terms."""
        if self.can_create:
            self._edit(glossary, entries, self.library.save, saved=saved)

    @Slot()
    def edit(self) -> None:
        self._load_editor(adds=False)

    @Slot()
    def add_term(self) -> None:
        self._load_editor(adds=True)

    def _load_editor(self, *, adds: bool) -> None:
        glossary = self._selected()
        if self.can_change and glossary is not None:

            def loaded(entries: tuple[GlossaryEntry, ...]) -> None:
                # The user can have moved on while the terms were loading.
                if self._visible and self.can_change and self._selected() is glossary:
                    self._edit(glossary, entries, self.library.save, adds=adds)

            # The shown terms can be missing after a failed load, and saving them would delete all.
            self.library.load_entries(glossary, loaded)

    @Slot()
    def ask_to_delete(self) -> None:
        if self.can_change:
            self.delete_requested.emit(self.name)

    def delete(self) -> None:
        glossary = self._selected()
        if self.can_change and glossary is not None:
            self.library.delete(glossary)

    @Slot(QUrl)
    def import_file(self, url: QUrl) -> None:
        if not self.can_create:
            return
        path = Path(url.toLocalFile())

        def save(glossary: Glossary, _entries: tuple[GlossaryEntry, ...]) -> None:
            self.library.import_file(path, glossary)

        self._edit(Glossary(path.stem, *self._translation.languages), (), save, metadata_only=True)

    @Slot(QUrl, bool)
    def export_file(self, url: QUrl, as_tsv: bool) -> None:
        glossary = self._selected()
        if self.can_change and glossary is not None:
            path = Path(url.toLocalFile())
            if not path.suffix:
                path = path.with_suffix(".tsv" if as_tsv else ".csv")
            self.library.export_file(glossary, path)
