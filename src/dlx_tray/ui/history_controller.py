"""Search and change the entries of a database without depending on a view."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from dlx_tray.services.history import EntryStore, HistoryEntry, HistoryStore, SavedStore

log = logging.getLogger(__name__)

_SEARCH_DELAY_MS = 180


class _HistoryQuery[S: EntryStore](QThread):
    def __init__(
        self,
        open_store: Callable[[], S],
        query: str,
        change: Callable[[S], None] | None,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.query = query
        self.changes = change is not None
        self.entries: list[HistoryEntry] | None = None
        self._open_store = open_store
        self._change = change

    def run(self) -> None:
        try:
            store = self._open_store()
            if self._change is not None:
                self._change(store)
            self.entries = store.search(self.query)
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("Could not access translation history (%s)", type(exc).__name__)


class EntryController[S: EntryStore](QObject):
    # The entries were replaced.
    loaded = Signal()
    # Availability or the message changed.
    changed = Signal()
    # The last query ended after stop().
    stopped = Signal()

    def __init__(self, open_store: Callable[[], S], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._open_store = open_store
        self._worker: _HistoryQuery[S] | None = None
        # A deletion that waits for a running query.
        self._next: Callable[[S], None] | None = None
        self._stopping = False
        self.query = ""
        self.entries: list[HistoryEntry] = []
        self.is_current = False
        self.message = ""
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(_SEARCH_DELAY_MS)
        self._debounce.timeout.connect(self.load)

    @property
    def is_loading(self) -> bool:
        return self._worker is not None or self._debounce.isActive()

    @property
    def can_search(self) -> bool:
        return not self._stopping and (self._worker is None or not self._worker.changes)

    def entry(self, row: int) -> HistoryEntry | None:
        """Return an entry the user can act on, or None while the list is out of date."""
        return self.entries[row] if self.is_current and 0 <= row < len(self.entries) else None

    @Slot(str)
    def search(self, query: str) -> None:
        self.query = query
        self.is_current = False
        # A search that waits is no failure.
        self._debounce.start()
        self.changed.emit()

    @Slot()
    def load(self) -> None:
        if self._worker is None and not self._stopping:
            self._start()

    def delete(self, row: int) -> None:
        entry = self.entry(row)
        if entry is not None:
            self.delete_entry(entry.id)

    def delete_entry(self, entry_id: int) -> None:
        """Delete an entry that the user chose, even if the list is being read again."""

        def delete(store: S) -> None:
            store.delete(entry_id)

        if self._worker is None:
            self._start(delete)
        else:
            self._next = delete

    def _start(self, change: Callable[[S], None] | None = None) -> None:
        self._next = None
        worker = _HistoryQuery(self._open_store, self.query, change, self)
        self._worker = worker
        self.is_current = False
        self.message = self.loading_text()
        self.changed.emit()
        worker.finished.connect(self._finished)
        worker.start()

    @Slot()
    def _finished(self) -> None:
        worker = self._worker
        assert worker is not None
        worker.wait()
        self._worker = None
        worker.deleteLater()
        if self._next is not None:
            # A confirmed deletion happens even while the window closes.
            self._start(self._next)
            return
        if self._stopping:
            self.stopped.emit()
            return
        if worker.query != self.query:
            self.changed.emit()
            if not self._debounce.isActive():
                self.load()
            return
        self._debounce.stop()
        self.entries = worker.entries or []
        self.is_current = worker.entries is not None
        if not self.is_current:
            self.message = self.failure_text()
        elif self.entries:
            self.message = ""
        else:
            self.message = (
                self.tr("No matching translations.") if worker.query else self.empty_text()
            )
        self.loaded.emit()
        self.changed.emit()

    def stop(self) -> bool:
        """Stop searching. Return False if a query is still running and will emit stopped."""
        self._debounce.stop()
        if self._worker is None:
            return True
        self._stopping = True
        self.changed.emit()
        return False

    def resume(self) -> None:
        """Search again after the view stayed open."""
        if self._stopping:
            self._stopping = False
            self.changed.emit()
            self.load()

    def wait(self) -> None:
        if self._worker is not None:
            self._worker.wait()

    # Wording

    def loading_text(self) -> str:
        raise NotImplementedError

    def failure_text(self) -> str:
        raise NotImplementedError

    def empty_text(self) -> str:
        raise NotImplementedError


class HistoryController(EntryController[HistoryStore]):
    @property
    def can_clear(self) -> bool:
        return self.is_current and (bool(self.entries) or bool(self.query))

    def clear(self) -> None:
        if self.can_clear:
            self._start(HistoryStore.clear)

    def loading_text(self) -> str:
        return self.tr("Loading history…")

    def failure_text(self) -> str:
        return self.tr("Could not access translation history.")

    def empty_text(self) -> str:
        return self.tr("History is empty.")


class SavedController(EntryController[SavedStore]):
    def loading_text(self) -> str:
        return self.tr("Loading saved translations…")

    def failure_text(self) -> str:
        return self.tr("Could not access saved translations.")

    def empty_text(self) -> str:
        return self.tr("Nothing is saved yet. Use the star next to a translation.")
