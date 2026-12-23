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


class GlossaryModel(QAbstractListModel):
    def __init__(self, names: dict[Language, str], parent: QObject) -> None:
        super().__init__(parent)
        self._names = names
        self.glossaries: tuple[Glossary, ...] = ()

    def replace(self, glossaries: tuple[Glossary, ...]) -> None:
        self.beginResetModel()
        self.glossaries = glossaries
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.glossaries)

    def roleNames(self) -> dict[int, QByteArray]:
        return {role.value: QByteArray(role.name.lower().encode()) for role in _Role}

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> str | None:
        if not index.isValid():
            return None
        glossary = self.glossaries[index.row()]
        if role == _Role.NAME:
            return glossary.name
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
    ) -> None:
        super().__init__(parent)
        self._glossary = glossary
        self._save = save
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
        self._glossary = glossary
        self.library = GlossaryLibrary(path, self)
        self._model = GlossaryModel(names, self)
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
        # The library announces its state before it hands over a result.
        self.library.changed.connect(self._load_entries, Qt.ConnectionType.QueuedConnection)
        glossary.changed.connect(self.changed)
        translation.languages_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        operations.busy_changed.connect(self.changed)

    @Slot(bool)
    def show(self, visible: bool) -> None:
        self._visible = visible
        if visible and not self.library.is_busy:
            selected = self._selected()
            self.library.refresh(selected.id if selected is not None else self._glossary.active_id)

    # List

    @qt_property(QObject)
    def model(self) -> QObject:
        return self._model

    @qt_property(str, notify=changed)
    def message(self) -> str:
        if self.library.is_busy and self._loading:
            return ""
        if not self.library.message and not self._model.glossaries and not self.library.is_busy:
            return self.tr("No glossaries yet.")
        return self.library.message

    @Slot(int)
    def _show_glossaries(self, row: int) -> None:
        self._model.replace(self.library.glossaries)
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
        glossary = self._selected()
        return (
            self.can_change
            and self._entries is not None
            and self._translation.ai_mode
            and glossary is not None
            and glossary.supports(*self._translation.languages)
        )

    @property
    def active_id(self) -> int | None:
        return self._glossary.active_id

    @qt_property(str, notify=changed)
    def active_name(self) -> str:
        """The glossary chosen for translation."""
        active = self._glossary.active
        return active[0].name if active is not None else ""

    @Slot()
    def use(self) -> None:
        glossary = self._selected()
        if self.can_use and glossary is not None and self._entries is not None:
            self._glossary.use((glossary, self._entries))

    @Slot()
    def stop_using(self) -> None:
        if not self._operations.is_busy:
            self._glossary.use(None)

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
        saved: Callable[[], None] | None = None,
    ) -> None:
        def save_when_idle(updated: Glossary, terms: tuple[GlossaryEntry, ...]) -> None:
            if self.can_create:
                self._saving = True
                save(updated, terms)

        self._saved = saved
        self._editor = GlossaryEditor(
            glossary, entries, save_when_idle, self, metadata_only=metadata_only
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
        glossary = self._selected()
        if self.can_change and glossary is not None:

            def loaded(entries: tuple[GlossaryEntry, ...]) -> None:
                # The user can have moved on while the terms were loading.
                if self._visible and self.can_change and self._selected() is glossary:
                    self._edit(glossary, entries, self.library.save)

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
