"""Star translations and know which ones are saved, without depending on a view."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Slot

from dlx_tray.services.history import SavedStore, Translation

log = logging.getLogger(__name__)


class _SavedAccess(QThread):
    def __init__(
        self, path: Path, change: Callable[[SavedStore], None] | None, parent: QObject
    ) -> None:
        super().__init__(parent)
        self.changes = change is not None
        self.keys: frozenset[bytes] | None = None
        self._path = path
        self._change = change

    def run(self) -> None:
        try:
            # Reading must not create a database for somebody who saves nothing.
            if self._change is None and not self._path.exists():
                self.keys = frozenset()
                return
            store = SavedStore(self._path)
            if self._change is not None:
                self._change(store)
            self.keys = store.keys()
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("Could not access saved translations (%s)", type(exc).__name__)


class SavedTranslations(QObject):
    # The saved entries, or whether the star can be used, changed.
    changed = Signal()
    # A star added or removed an entry.
    stored = Signal()
    message_changed = Signal(str)
    # The last access ended after stop().
    stopped = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._path: Path | None = None
        self._keys: frozenset[bytes] = frozenset()
        self._worker: _SavedAccess | None = None
        self._stale = False
        # The change a star asked for while the keys were being read.
        self._next: Callable[[SavedStore], None] | None = None
        self._message = ""

    @property
    def _is_changing(self) -> bool:
        running = self._worker is not None and self._worker.changes
        return running or self._next is not None

    @property
    def can_change(self) -> bool:
        return self._path is not None and not self._is_changing

    def contains(self, key: bytes) -> bool:
        return key in self._keys

    def set_path(self, path: Path) -> None:
        if path != self._path:
            self._path = path
            self.refresh()

    @Slot()
    def refresh(self) -> None:
        """Read again which translations are saved."""
        if self._worker is None:
            self._start()
        else:
            self._stale = True

    def toggle(self, translation: Translation) -> None:
        """Save the translation, or remove its saved entry."""
        if not self.can_change:
            return
        key = translation.key
        # Do what the star showed, even if a running access finds something else.
        if self.contains(key):
            self._message = self.tr("Removed from saved translations.")
            self._next = lambda store: store.remove(key)
        else:
            self._message = self.tr("Translation added to Saved.")
            self._next = lambda store: store.add(translation)
        if self._worker is None:
            self._start()
        else:
            self.changed.emit()

    def _start(self) -> None:
        if self._path is None:
            return
        change, self._next = self._next, None
        self._stale = False
        worker = _SavedAccess(self._path, change, self)
        self._worker = worker
        worker.finished.connect(self._finished)
        worker.start()
        self.changed.emit()

    @Slot()
    def _finished(self) -> None:
        worker, self._worker = self._worker, None
        assert worker is not None
        worker.wait()
        worker.deleteLater()
        if worker.keys is not None:
            self._keys = worker.keys
        if worker.changes:
            self.message_changed.emit(
                self._message
                if worker.keys is not None
                else self.tr("Could not change the saved translations.")
            )
            self.stored.emit()
        if self._next is not None or self._stale:
            self._start()
        self.changed.emit()
        if self._worker is None:
            self.stopped.emit()

    def stop(self) -> bool:
        """Return False if a star is still being stored and stopped will be emitted."""
        self._stale = False
        return not self._is_changing

    def wait(self) -> None:
        if self._worker is not None:
            self._worker.wait()
