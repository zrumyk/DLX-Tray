"""Show and edit glossary terms in QML lists."""

from __future__ import annotations

from collections.abc import Iterable
from enum import IntEnum

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
    Slot,
)

from dlx_tray.core.models import GlossaryEntry
from dlx_tray.services.glossary import validate_entries
from dlx_tray.ui.qt_property import qt_property


class _Role(IntEnum):
    SOURCE_TERM = Qt.ItemDataRole.UserRole
    TARGET_TERM = Qt.ItemDataRole.UserRole + 1
    POS = Qt.ItemDataRole.UserRole + 2
    NOTES = Qt.ItemDataRole.UserRole + 3
    PRIORITY = Qt.ItemDataRole.UserRole + 4
    CHOSEN = Qt.ItemDataRole.UserRole + 5


_CHOSEN = _Role.CHOSEN - _Role.SOURCE_TERM


class TermModel(QAbstractListModel):
    changed = Signal()

    def __init__(self, entries: Iterable[GlossaryEntry], parent: QObject) -> None:
        super().__init__(parent)
        self._rows: list[list[str | bool]] = []
        self.replace(entries)

    def replace(self, entries: Iterable[GlossaryEntry]) -> None:
        self.beginResetModel()
        self._rows = [
            [
                entry.source_term,
                entry.target_term,
                entry.pos or "",
                entry.notes or "",
                str(entry.priority),
                False,
            ]
            for entry in entries
        ]
        self.endResetModel()
        self.changed.emit()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def roleNames(self) -> dict[int, QByteArray]:
        return {role.value: QByteArray(role.name.lower().encode()) for role in _Role}

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> str | bool | None:
        if not index.isValid() or not _Role.SOURCE_TERM <= role <= _Role.CHOSEN:
            return None
        return self._rows[index.row()][role - _Role.SOURCE_TERM]

    @qt_property(int, notify=changed)
    def count(self) -> int:
        return len(self._rows)

    @qt_property(bool, notify=changed)
    def has_chosen(self) -> bool:
        return any(row[_CHOSEN] for row in self._rows)

    def _set(self, row: int, column: int, value: str | bool) -> None:
        if 0 <= row < len(self._rows) and self._rows[row][column] != value:
            self._rows[row][column] = value
            index = self.index(row)
            self.dataChanged.emit(index, index, [_Role.SOURCE_TERM + column])

    @Slot(int, int, str)
    def edit(self, row: int, column: int, text: str) -> None:
        self._set(row, column, text)

    @Slot(int, bool)
    def choose(self, row: int, chosen: bool) -> None:
        self._set(row, _CHOSEN, chosen)
        self.changed.emit()

    @Slot()
    def add(self) -> None:
        row = len(self._rows)
        self.beginInsertRows(QModelIndex(), row, row)
        self._rows.append(["", "", "", "", "0", False])
        self.endInsertRows()
        self.changed.emit()

    @Slot()
    def remove_chosen(self) -> None:
        for row in reversed(range(len(self._rows))):
            if self._rows[row][_CHOSEN]:
                self.beginRemoveRows(QModelIndex(), row, row)
                del self._rows[row]
                self.endRemoveRows()
        self.changed.emit()

    def entries(self) -> tuple[GlossaryEntry, ...]:
        """Return the terms or raise ValueError if they cannot be saved."""
        result = []
        for source, target, pos, notes, priority, _chosen in self._rows:
            result.append(
                GlossaryEntry(
                    str(source),
                    str(target),
                    int(priority or "0"),
                    str(pos) or None,
                    str(notes) or None,
                )
            )
        return validate_entries(result)
