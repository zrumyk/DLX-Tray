"""Keep a copy of an unsaved translation, and offer the ones that an earlier start has left."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path

from PySide6.QtCore import QDateTime, QLocale, QObject, QThread, Signal, Slot

from dlx_tray.fileio.translation import SourceOverwriteError
from dlx_tray.services.recovery import (
    RecoveryStore,
    UnsavedFile,
    new_key,
    save_beside_others,
    save_copy,
)
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.workers import FileIOWorker

log = logging.getLogger(__name__)


class _Work(QThread):
    def __init__(self, work: Callable[[], object], parent: QObject) -> None:
        super().__init__(parent)
        self._work = work
        self.result: object = None
        self.failed = False

    def run(self) -> None:
        try:
            self.result = self._work()
        except Exception as exc:
            # The message could contain the name of the file.
            log.warning("Could not keep an unsaved translation (%s)", type(exc).__name__)
            self.failed = True


class Recovery(QObject):
    # The files of an earlier start, or a message about them, changed.
    changed = Signal()
    # Whether the translation of now has a copy changed.
    copy_changed = Signal()
    # An earlier start has left files.
    found = Signal()

    def __init__(self, operations: Operations, folder: Path, parent: QObject) -> None:
        super().__init__(parent)
        self._operations = operations
        self._store = RecoveryStore(folder)
        self._files: tuple[UnsavedFile, ...] = ()
        self._problem = ""
        # The copy of the translation that is open now.
        self._key = ""
        # The copies of a list of files.
        self._also: set[str] = set()
        self._failed: set[str] = set()
        self._copy_failed = False
        # A copy is written with the key that it gets. The user can save before it is ready.
        self._writing: dict[_Work, str] = {}
        self._removing: dict[_Work, str] = {}
        # Another program held these copies, so the end of the app tries once more.
        self._stubborn: set[str] = set()
        self._reading: _Work | None = None
        # The keys that are saved, filled by the thread that saves.
        self._saved_keys: list[str] = []

    # The open translation

    def keep(self, name: str, source: Path, export: Callable[[Path], object]) -> None:
        self.drop()
        self._key = key = new_key()
        work = _Work(partial(self._store.write, key, name, source, export), self)
        self._writing[work] = key
        work.finished.connect(partial(self._written, work))
        work.start()

    def keep_also(self, name: str, source: Path, export: Callable[[Path], object]) -> str:
        """Keep one of several translations. Its key is needed to drop it."""
        key = new_key()
        self._also.add(key)
        work = _Work(partial(self._store.write, key, name, source, export), self)
        self._writing[work] = key
        work.finished.connect(partial(self._written, work))
        work.start()
        return key

    def drop_also(self, key: str) -> None:
        self._also.discard(key)
        if key not in self._writing.values():
            self._remove(key)
        if key in self._failed:
            self._failed.discard(key)
            self.copy_changed.emit()

    def drop(self) -> None:
        """Forget the copy, because the translation is saved or no longer wanted."""
        key, self._key = self._key, ""
        if key and key not in self._writing.values():
            self._remove(key)
        self._set_copy_failed(False)

    def _written(self, work: _Work) -> None:
        key = self._writing.pop(work, "")
        if not key:
            return
        work.wait()
        if key in self._also:
            if work.failed:
                self._failed.add(key)
                self.copy_changed.emit()
        elif key != self._key:
            self._remove(key)
        elif work.failed:
            self._set_copy_failed(True)
        work.deleteLater()

    def _set_copy_failed(self, failed: bool) -> None:
        if failed != self._copy_failed:
            self._copy_failed = failed
            self.copy_changed.emit()

    def _remove(self, key: str) -> None:
        work = _Work(partial(self._store.remove, key), self)
        self._removing[work] = key
        work.finished.connect(partial(self._removed, work))
        work.start()

    def _removed(self, work: _Work) -> None:
        key = self._removing.pop(work, "")
        if not key:
            return
        work.wait()
        offered = self.file(key) is not None
        if work.failed:
            self._stubborn.add(key)
            if offered:
                self._show_problem(self.tr("Another program uses this copy. Try again later."))
        elif offered:
            self._files = tuple(file for file in self._files if file.key != key)
            self.changed.emit()
        work.deleteLater()

    @qt_property(bool, notify=copy_changed)
    def copy_failed(self) -> bool:
        """Whether only the memory holds a finished translation."""
        return self._copy_failed or bool(self._failed)

    def wait(self) -> None:
        """Join every thread before the app ends."""
        for work in tuple(self._writing):
            work.wait()
            self._written(work)
        for work in tuple(self._removing):
            work.wait()
            self._removed(work)
        for key in self._stubborn:
            if self.file(key) is None:
                with suppress(OSError):
                    self._store.remove(key)
        if self._reading is not None:
            self._reading.wait()

    # The files of an earlier start

    def load(self) -> None:
        def read() -> tuple[UnsavedFile, ...]:
            self._store.clean()
            return self._store.list()

        self._reading = reading = _Work(read, self)
        reading.finished.connect(self._loaded)
        reading.start()

    @Slot()
    def _loaded(self) -> None:
        reading, self._reading = self._reading, None
        if reading is None:
            return
        reading.wait()
        if isinstance(reading.result, tuple):
            self._files = reading.result
        reading.deleteLater()
        if self._files:
            self.changed.emit()
            self.found.emit()

    @property
    def unsaved(self) -> tuple[UnsavedFile, ...]:
        return self._files

    @qt_property("QVariantList", notify=changed)
    def files(self) -> list[dict[str, str]]:
        locale = QLocale()
        short = QLocale.FormatType.ShortFormat
        return [
            {
                "key": file.key,
                "name": file.name,
                "kind": file.content.suffix.removeprefix(".").replace("markdown", "md"),
                "time": locale.toString(
                    QDateTime.fromSecsSinceEpoch(int(file.created.timestamp())), short
                ),
            }
            for file in self._files
        ]

    @qt_property(str, notify=changed)
    def problem(self) -> str:
        return self._problem

    def file(self, key: str) -> UnsavedFile | None:
        return next((file for file in self._files if file.key == key), None)

    def save(self, key: str, destination: Path) -> None:
        file = self.file(key)
        if file is None or self._operations.is_busy:
            return
        if not destination.suffix:
            destination = destination.with_suffix(file.content.suffix)
        if destination.suffix.lower() != file.content.suffix:
            self._show_problem(
                self.tr("Choose a supported file extension ({extensions}).").format(
                    extensions=file.content.suffix
                )
            )
            return
        self._start((file,), lambda file: save_copy(file, destination))

    def save_all(self, folder: Path) -> None:
        if self._files and not self._operations.is_busy:
            self._start(self._files, lambda file: save_beside_others(file, folder))

    def _start(self, files: tuple[UnsavedFile, ...], save: Callable[[UnsavedFile], object]) -> None:
        self._saved_keys = saved = []
        self._show_problem("")

        def work() -> None:
            failure: Exception | None = None
            for file in files:
                # One file that cannot be written must not keep the others here.
                try:
                    save(file)
                except (OSError, ValueError) as exc:
                    failure = exc
                else:
                    saved.append(file.key)
            if failure is not None:
                raise failure

        worker = FileIOWorker(work)
        worker.finished.connect(self._saved)
        worker.failed.connect(self._save_failed)
        self._operations.start(worker, self.tr("Saving translation…"), cancellable=False)

    @Slot()
    def _saved(self) -> None:
        self.delete(*self._saved_keys)

    @Slot(object)
    def _save_failed(self, error: type[Exception]) -> None:
        # The others keep their copies.
        self.delete(*self._saved_keys)
        self._show_problem(
            self.tr("Choose a different name to keep the original file.")
            if issubclass(error, SourceOverwriteError)
            else self.tr("Could not save the translation. Check the destination and try again.")
        )

    def _show_problem(self, message: str) -> None:
        self._problem = message
        self.changed.emit()

    def delete(self, *keys: str) -> None:
        self._show_problem("")
        for key in keys:
            self._remove(key)
