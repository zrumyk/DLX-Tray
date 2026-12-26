"""Values and actions of the QML pages with recent and saved translations."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import IntEnum
from functools import partial
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QDate,
    QDateTime,
    QLocale,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import QTextDocument

from dlx_tray.core.models import Language
from dlx_tray.services.history import EntryStore, HistoryEntry, HistoryStore, SavedStore
from dlx_tray.ui.history_controller import EntryController, HistoryController, SavedController
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.philology_text import AI_NAME, PROVIDER_NAMES
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.saved_controller import SavedTranslations
from dlx_tray.ui.text_loader import TextLoader

_PREVIEW_CHARS = 160


class _Role(IntEnum):
    WHEN = Qt.ItemDataRole.UserRole
    LANGUAGES = Qt.ItemDataRole.UserRole + 1
    SOURCE = Qt.ItemDataRole.UserRole + 2
    TARGET = Qt.ItemDataRole.UserRole + 3
    SAVED = Qt.ItemDataRole.UserRole + 4
    BY_AI = Qt.ItemDataRole.UserRole + 5


class HistoryModel(QAbstractListModel):
    """Format the entries that are in view."""

    def __init__(
        self, names: dict[Language, str], saved: SavedTranslations | None, parent: QObject
    ) -> None:
        super().__init__(parent)
        self._names = names
        self._saved = saved
        # Hashing a long text takes a moment, so it happens once and only for rows in view.
        self._keys: dict[int, bytes] = {}
        if saved is not None:
            saved.changed.connect(self._saved_changed)
        self.entries: list[HistoryEntry] = []

    def replace(self, entries: list[HistoryEntry]) -> None:
        self.beginResetModel()
        self.entries = entries
        self._keys.clear()
        self.endResetModel()

    @Slot()
    def _saved_changed(self) -> None:
        if self.entries:
            last = self.index(len(self.entries) - 1)
            self.dataChanged.emit(self.index(0), last, [_Role.SAVED.value])

    def is_saved(self, row: int) -> bool:
        if self._saved is None or not 0 <= row < len(self.entries):
            return False
        entry = self.entries[row]
        key = self._keys.get(entry.id)
        if key is None:
            key = self._keys[entry.id] = entry.key
        return self._saved.contains(key)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.entries)

    def roleNames(self) -> dict[int, QByteArray]:
        return {role.value: QByteArray(role.name.lower().encode()) for role in _Role}

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> str | bool | None:
        if not index.isValid():
            return None
        entry = self.entries[index.row()]
        if role == _Role.WHEN:
            return self.time_text(entry.created_at)
        if role == _Role.LANGUAGES:
            return f"{self.language(entry.source_lang)} → {self.language(entry.target_lang)}"
        if role == _Role.SAVED:
            return self.is_saved(index.row())
        if role == _Role.BY_AI:
            return AI_NAME in entry.provider.split(", ")
        if role == _Role.TARGET:
            return " ".join(entry.target_text[:_PREVIEW_CHARS].split())
        if role == _Role.SOURCE:
            source = " ".join(entry.source_text[:_PREVIEW_CHARS].split())
            if entry.file_name:
                return self.tr("{file}: {text}").format(file=entry.file_name, text=source)
            return source
        return None

    def language(self, language: Language) -> str:
        return self._names.get(language, language.value)

    def time_text(self, created_at: datetime) -> str:
        moment = QDateTime.fromMSecsSinceEpoch(int(created_at.timestamp() * 1000))
        locale = QLocale()
        time = locale.toString(moment.time(), QLocale.FormatType.ShortFormat)
        today = QDate.currentDate()
        if moment.date() == today:
            return self.tr("Today, {time}").format(time=time)
        if moment.date() == today.addDays(-1):
            return self.tr("Yesterday, {time}").format(time=time)
        return locale.toString(moment, QLocale.FormatType.ShortFormat)


class EntriesPage[S: EntryStore](QObject):
    """A searched list with a preview of the selected entry."""

    changed = Signal()
    selection_changed = Signal()
    # The user wants an entry in the editors.
    opened = Signal(object)
    # The last query ended after stop().
    stopped = Signal()

    def __init__(
        self,
        make_controller: Callable[[Callable[[], S]], EntryController[S]],
        names: dict[Language, str],
        operations: Operations,
        parent: QObject,
        saved: SavedTranslations | None = None,
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self._store: Callable[[], S] | None = None
        self._visible = False
        # Whether new entries are added.
        self._is_off = False
        self._history = make_controller(self._open_store)
        self._history.setParent(self)
        self._model = HistoryModel(names, saved, self)
        self._loader = TextLoader(self)
        self.source_document = QTextDocument(self)
        self.target_document = QTextDocument(self)
        self._row = -1
        self._shown: HistoryEntry | None = None
        self._history.loaded.connect(self._show_entries)
        self._history.changed.connect(self.changed)
        self._history.stopped.connect(self.stopped)
        operations.busy_changed.connect(self.changed)
        operations.stopped.connect(self.reload)

    def _open_store(self) -> S:
        if self._store is None:
            raise OSError("No database")
        return self._store()

    def _set_store(self, open_store: Callable[[], S]) -> None:
        self._store = open_store
        self.reload()

    @Slot(bool)
    def show(self, visible: bool) -> None:
        self._visible = visible
        self.reload()

    @Slot()
    def reload(self) -> None:
        # A finished translation adds an entry.
        if self._visible:
            self._history.load()

    def stop(self) -> bool:
        """Stop reading. Return False if a query is still running and will emit stopped."""
        return self._history.stop()

    def resume(self) -> None:
        """Read again, because the window stayed open."""
        self._history.resume()

    def wait(self) -> None:
        self._history.wait()

    # List

    @qt_property(QObject)
    def model(self) -> QObject:
        return self._model

    @qt_property(str, notify=changed)
    def message(self) -> str:
        return self._history.message

    @qt_property(str, notify=changed)
    def situation(self) -> str:
        """What the page shows: `list`, `loading`, `failed`, `nothing`, `off` or `empty`."""
        if self._model.entries:
            return "list"
        if self._history.is_loading:
            return "loading"
        if not self._history.is_current:
            return "failed"
        if self._history.query:
            return "nothing"
        return "off" if self._is_off else "empty"

    @qt_property(int, notify=changed)
    def count(self) -> int:
        return len(self._model.entries)

    @qt_property(bool, notify=changed)
    def can_search(self) -> bool:
        return self._history.can_search

    @Slot(str)
    def search(self, query: str) -> None:
        self._history.search(query)

    @Slot()
    def _show_entries(self) -> None:
        entries = self._history.entries
        previous = self._shown.id if self._shown is not None else None
        same = next((row for row, entry in enumerate(entries) if entry.id == previous), None)
        self._model.replace(entries)
        # The neighbour of a deleted entry takes its place.
        self._select(same if same is not None else min(max(self._row, 0), len(entries) - 1))

    # Selected entry

    @qt_property(int, notify=selection_changed)
    def row(self) -> int:
        return self._row

    @Slot(int)
    def select(self, row: int) -> None:
        if 0 <= row < len(self._model.entries) and row != self._row:
            self._select(row)

    def _select(self, row: int) -> None:
        self._row = row
        entry = self._model.entries[row] if row >= 0 else None
        if entry != self._shown:
            self._shown = entry
            self._loader.replace(self.source_document, entry.source_text if entry else "")
            self._loader.replace(self.target_document, entry.target_text if entry else "")
        self.selection_changed.emit()
        self.changed.emit()

    @qt_property(str, notify=selection_changed)
    def heading(self) -> str:
        entry = self._shown
        if entry is None:
            return ""
        parts = [
            self._model.time_text(entry.created_at),
            self.tr("Provider: {name}").format(
                name=", ".join(
                    PROVIDER_NAMES.get(name, name) for name in entry.provider.split(", ")
                )
            ),
        ]
        return " · ".join([entry.file_name, *parts] if entry.file_name else parts)

    @qt_property(str, notify=selection_changed)
    def source_language(self) -> str:
        return self._model.language(self._shown.source_lang) if self._shown else ""

    @qt_property(str, notify=selection_changed)
    def target_language(self) -> str:
        return self._model.language(self._shown.target_lang) if self._shown else ""

    @qt_property(bool, notify=changed)
    def can_change(self) -> bool:
        """Whether the selected entry can be opened or deleted."""
        return self._history.entry(self._row) is not None and not self._operations.is_busy

    # What only some pages offer. A property of a subclass could not use the signal of this class.

    @qt_property(bool, notify=changed)
    def can_clear(self) -> bool:
        return self._can_clear()

    def _can_clear(self) -> bool:
        return False

    @qt_property(bool, notify=changed)
    def is_saved(self) -> bool:
        """Whether the selected entry has a star."""
        return self._model.is_saved(self._row)

    @qt_property(bool, notify=changed)
    def can_star(self) -> bool:
        return self._can_star()

    def _can_star(self) -> bool:
        return False

    @Slot()
    def open(self) -> None:
        if self.can_change:
            self.opened.emit(self._history.entry(self._row))

    @Slot()
    def delete(self) -> None:
        if self.can_change:
            self._history.delete(self._row)


class HistoryPage(EntriesPage[HistoryStore]):
    clear_requested = Signal()

    def __init__(
        self,
        names: dict[Language, str],
        operations: Operations,
        saved: SavedTranslations,
        parent: QObject,
    ) -> None:
        self._saved = saved
        super().__init__(self._make_controller, names, operations, parent, saved)
        saved.changed.connect(self.changed)

    def _make_controller(self, open_store: Callable[[], HistoryStore]) -> HistoryController:
        self._recent = HistoryController(open_store)
        return self._recent

    def set_store(self, path: Path, limit: int, *, enabled: bool) -> None:
        self._is_off = not enabled
        self._set_store(partial(HistoryStore, path, limit))

    def _can_clear(self) -> bool:
        return self._recent.can_clear and not self._operations.is_busy

    @Slot()
    def ask_to_clear(self) -> None:
        if self.can_clear:
            self.clear_requested.emit()

    def clear(self) -> None:
        if self.can_clear:
            self._recent.clear()

    def _can_star(self) -> bool:
        return self.can_change and self._saved.can_change

    @Slot()
    def toggle_saved(self) -> None:
        entry = self._history.entry(self._row)
        if self.can_star and entry is not None:
            self._saved.toggle(entry)


class SavedPage(EntriesPage[SavedStore]):
    # Deleting asks first, because this can be the only copy.
    delete_requested = Signal(object)
    deleted = Signal()

    def __init__(self, names: dict[Language, str], operations: Operations, parent: QObject) -> None:
        super().__init__(SavedController, names, operations, parent)
        self._deleting = False
        self._history.loaded.connect(self._loaded)

    def set_store(self, path: Path) -> None:
        self._set_store(partial(SavedStore, path))

    @Slot()
    def ask_to_delete(self) -> None:
        if self.can_change:
            self.delete_requested.emit(self._history.entry(self._row))

    def delete_entry(self, entry: HistoryEntry) -> None:
        """Delete the confirmed entry, whichever one is selected by now."""
        self._deleting = True
        self._history.delete_entry(entry.id)

    @Slot()
    def _loaded(self) -> None:
        if self._deleting:
            self._deleting = False
            self.deleted.emit()
