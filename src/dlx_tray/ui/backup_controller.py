"""Values and actions of the backup in the settings and of its dialog (ADR-087)."""

from __future__ import annotations

import errno
import logging
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Event
from typing import Literal

from PySide6.QtCore import QDate, QLocale, QObject, QStandardPaths, QThread, QUrl, Signal, Slot

from dlx_tray.services import backup, restore
from dlx_tray.services.backup import (
    Backup,
    BackupCancelledError,
    Counts,
    DamagedBackupError,
    LargeBackupError,
    NewerBackupError,
)
from dlx_tray.services.restore import Failure, Mode, Result
from dlx_tray.ui.explorer import select_in_explorer
from dlx_tray.ui.qt_property import qt_property

log = logging.getLogger(__name__)

type Stage = Literal["", "make", "work", "restore", "problem"]
# What the button beside a message does.
type Action = Literal["", "show", "again"]


class _Work[T](QThread):
    progress = Signal(float)

    def __init__(self, work: Callable[[_Work[T]], T], parent: QObject) -> None:
        super().__init__(parent)
        self._work = work
        self.cancelled = Event()
        self.result: T | None = None
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            self.result = self._work(self)
        except BackupCancelledError as exc:
            self.error = exc
        except Exception as exc:
            # The message could contain a name or a text.
            log.warning("Could not finish the work on a backup (%s)", type(exc).__name__)
            self.error = exc

    def report(self, share: float) -> None:
        if self.cancelled.is_set():
            raise BackupCancelledError
        self.progress.emit(share)


class Backups(QObject):
    changed = Signal()
    progress_changed = Signal()
    # The backup needs a place and a name.
    save_requested = Signal(bool)
    # Ask about unsaved work, and then call `stage_restore`.
    restore_requested = Signal(str)
    # Everything is prepared, so the app can end and start again.
    restart_requested = Signal()
    # How many changes an undo would take away.
    undo_requested = Signal(int)
    # The result of a restore waits in the settings.
    result_found = Signal()

    def __init__(self, folder: Path, version: str, language: str, parent: QObject) -> None:
        super().__init__(parent)
        self._folder = folder
        self._version = version
        self._locale = QLocale(language)
        self.history_limit = 500
        self._stage: Stage = ""
        self._work: _Work | None = None
        # Also the work whose result nobody waits for.
        self._running: set[_Work] = set()
        self._share = 0.0
        self._title = ""
        self._counts = Counts(0, 0, 0)
        self._source = Path()
        self._copy: Backup | None = None
        # All entries of a merged history, and how many of them are over its limit.
        self._merged = 0, 0
        self._with_history = False
        self._problem: dict[str, str] = {}
        self._made: Path | None = None
        self._note = ""
        self._note_action: Action = ""
        self._note_warns = False
        self._result: Result | None = None
        self._lacks_key = False
        self._reveals = False
        self.restarts = False

    # State

    @qt_property(str, notify=changed)
    def stage(self) -> str:
        return self._stage

    @qt_property(str, notify=changed)
    def title(self) -> str:
        """What the work does."""
        return self._title

    @qt_property(float, notify=progress_changed)
    def progress(self) -> float:
        return self._share

    @qt_property("QVariantMap", notify=changed)
    def counts(self) -> dict[str, int]:
        """What a new backup would hold."""
        return {
            "glossaries": self._counts.glossaries,
            "saved": self._counts.saved,
            "history": self._counts.history or 0,
        }

    @qt_property("QVariantMap", notify=changed)
    def copy(self) -> dict[str, str]:
        """What the checked file holds, and what the two ways to restore it would do."""
        found = self._copy
        if found is None:
            return {}
        counts = found.counts
        total, dropped = self._merged
        if dropped:
            merge = self.tr(
                "Adds what is missing here. The settings stay as they are. The history would have "
                "{total} entries, and it keeps the last {limit}, so the {dropped} oldest go."
            ).format(total=total, limit=self.history_limit, dropped=dropped)
        else:
            merge = self.tr(
                "Adds what is missing here. Nothing is lost, and the settings stay as they are."
            )
        if counts.history is None:
            replace = self.tr(
                "The backup takes the place of the present glossaries, saved translations and "
                "settings. The history stays."
            )
        else:
            replace = self.tr(
                "The backup takes the place of the present glossaries, saved translations, "
                "settings and history."
            )
        return {
            "made": self.tr("Made on {date} in version {version}. The file is whole.").format(
                date=self._locale.toString(_day(found.created), "d MMMM yyyy"),
                version=found.version,
            ),
            "glossaries": str(counts.glossaries),
            "saved": str(counts.saved),
            "history": self.tr("none") if counts.history is None else str(counts.history),
            "merge": merge,
            "replace": replace,
        }

    @qt_property("QVariantMap", notify=changed)
    def problem(self) -> dict[str, str]:
        return self._problem

    @qt_property(str, notify=changed)
    def note(self) -> str:
        """What the last action has done, for the settings."""
        return self._note

    @qt_property(bool, notify=changed)
    def note_warns(self) -> bool:
        return self._note_warns

    @qt_property(str, notify=changed)
    def note_action(self) -> str:
        return self._note_action

    @qt_property(bool, notify=changed)
    def can_go_back(self) -> bool:
        return self._result is not None and self._result.can_undo

    @qt_property(str, notify=changed)
    def result(self) -> str:
        """What the last restore has done. It stays as long as there is a way back."""
        result = self._result
        if result is None:
            return ""
        if result.mode == "undo":
            return self.tr("Everything is as it was before the restore. New history has stayed.")
        added = result.added
        text = (
            self.tr(
                "The data is restored. New here: glossaries {glossaries}, saved translations "
                "{saved}, history {history}."
            )
            if added.history or added.known_history
            else self.tr(
                "The data is restored. New here: glossaries {glossaries}, saved translations "
                "{saved}."
            )
        )
        parts = [text.format(glossaries=added.glossaries, saved=added.saved, history=added.history)]
        known = added.known_glossaries + added.known_saved + added.known_history
        if result.mode == "merge" and known:
            parts.append(self.tr("Already here before: {count}.").format(count=known))
        if added.dropped:
            parts.append(
                self.tr("Oldest history entries over the limit are left out: {count}.").format(
                    count=added.dropped
                )
            )
        if self._lacks_key:
            parts.append(self.tr("Keys are not in a backup. If you use a DeepL key, enter it."))
        return " ".join(parts)

    # Make a backup

    @Slot()
    def ask_to_make(self) -> None:
        if not self._stage:
            self._start(
                lambda _work: backup.count_data(self._folder),
                self._counted,
                self.tr("Counting the data…"),
            )

    def _counted(self, work: _Work[Counts]) -> None:
        if work.result is None:
            self._show("")
            self._set_note(self.tr("Could not read the data of the app."), warns=True)
            return
        self._counts = work.result
        self._show("make")

    @Slot(bool)
    def name_file(self, with_history: bool) -> None:
        """The file dialog of Windows takes the place of this one."""
        if self._stage == "make":
            self._show("")
            self.save_requested.emit(with_history)

    @qt_property(QUrl, notify=changed)
    def suggested_url(self) -> QUrl:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        day = QDate.currentDate().toString("yyyy-MM-dd")
        return QUrl.fromLocalFile(str(Path(folder) / f"DLX Tray {day}{backup.SUFFIX}"))

    @Slot(QUrl, bool)
    def make(self, url: QUrl, with_history: bool) -> None:
        if self._stage:
            return
        path = Path(url.toLocalFile())
        if path.suffix.lower() != backup.SUFFIX:
            path = path.with_name(path.name + backup.SUFFIX)
        self._with_history = with_history
        self._made = path
        self._start(
            lambda work: backup.create(
                self._folder,
                path,
                version=self._version,
                with_history=with_history,
                progress=work.report,
            ),
            self._written,
            self.tr("Making the backup…"),
        )

    @qt_property(bool, notify=changed)
    def with_history(self) -> bool:
        """The last answer, for another try in another folder."""
        return self._with_history

    def _written(self, work: _Work[Counts]) -> None:
        self._show("")
        if isinstance(work.error, BackupCancelledError):
            return
        if work.result is not None:
            counts = work.result
            self._set_note(
                (
                    self.tr(
                        "Backup saved. Glossaries: {glossaries}, saved translations: {saved}, "
                        "with the settings and without the history."
                    )
                    if counts.history is None
                    else self.tr(
                        "Backup saved. Glossaries: {glossaries}, saved translations: {saved}, "
                        "history: {history}, with the settings."
                    )
                ).format(glossaries=counts.glossaries, saved=counts.saved, history=counts.history),
                action="show",
            )
            return
        if isinstance(work.error, PermissionError | FileNotFoundError):
            reason = self.tr("Could not make the backup: this folder cannot be written to.")
        elif _is_full(work.error):
            reason = self.tr("Could not make the backup: the disk is full.")
        elif isinstance(work.error, LargeBackupError):
            self._set_note(
                self.tr(
                    "Could not make the backup: there is too much data for one file. "
                    "Leave out the history, or export the largest glossaries by themselves."
                ),
                warns=True,
            )
            return
        else:
            reason = self.tr("Could not make the backup.")
        rest = self.tr("No incomplete file is left.")
        self._set_note(f"{reason} {rest}", warns=True, action="again")

    @Slot()
    def show_in_folder(self) -> None:
        if self._made is None:
            return
        try:
            if not self._made.exists():
                raise FileNotFoundError
            select_in_explorer(self._made)
        except OSError:
            self._set_note(self.tr("The backup is no longer in its folder."), warns=True)

    # Restore one

    @Slot(QUrl)
    def check(self, url: QUrl) -> None:
        """Look at the whole file, and show what is in it."""
        if self._stage:
            return
        self._source = path = Path(url.toLocalFile())

        def read(work: _Work) -> tuple[Backup, int]:
            found = backup.read(path, work.report)
            history = found.history
            if history is None:
                return found, 0
            present = backup.read_history(self._folder / backup.HISTORY)
            return found, len(restore.merged_history(present, history))

        self._start(read, self._checked, self.tr("Checking the backup…"))

    def _checked(self, work: _Work[tuple[Backup, int]]) -> None:
        if work.result is not None:
            self._copy, total = work.result
            self._merged = total, max(0, total - self.history_limit)
            self._show("restore")
        elif isinstance(work.error, BackupCancelledError):
            self._show("")
        else:
            self._show_problem(work.error)

    def _show_problem(self, error: Exception | None) -> None:
        nothing = self.tr("Nothing was changed.")
        if isinstance(error, NewerBackupError):
            title = self.tr("The backup comes from a newer version")
            text = self.tr("Update DLX Tray on this computer and try again.")
        elif isinstance(error, DamagedBackupError):
            title = self.tr("This file cannot be restored")
            text = self.tr("The file is damaged, or it is not a backup of DLX Tray.")
        elif _is_full(error):
            title, text = self.tr("Could not restore the data"), self.tr("The disk is full.")
        else:
            title = self.tr("Could not restore the data")
            text = self.tr("The file cannot be read. Check whether it is still in its folder.")
        self._problem = {"title": title, "text": f"{text} {nothing}"}
        self._show("problem")

    @Slot(str)
    def request_restore(self, mode: str) -> None:
        if self._stage == "restore":
            self._show("")
            self.restore_requested.emit(mode)

    def stage_restore(self, mode: Mode) -> None:
        """Prepare the next start. Nothing changes before it."""
        if self._stage:
            return
        folder, source, limit = self._folder, self._source, self.history_limit
        self._start(
            lambda work: restore.stage(
                folder, source, mode, history_limit=limit, progress=work.report
            ),
            self._staged,
            self.tr("Preparing the restart…"),
        )

    def _staged(self, work: _Work[None]) -> None:
        if work.cancelled.is_set():
            # Too late for the thread, but not for the next start.
            restore.withdraw(self._folder)
            self._show("")
        elif work.error is not None:
            self._show_problem(work.error)
        else:
            self.restarts = True
            self._show("")
            self.restart_requested.emit()

    def withdraw(self) -> None:
        """The app stays open after all."""
        if self.restarts:
            self.restarts = False
            restore.withdraw(self._folder)
            self.changed.emit()

    @Slot()
    def ask_to_undo(self) -> None:
        if not self._stage and self.can_go_back:
            self._start(
                lambda _work: restore.count_changes(self._folder),
                self._changes_counted,
                self.tr("Looking for later changes…"),
            )

    def _changes_counted(self, work: _Work[int]) -> None:
        self._show("")
        if work.result is None:
            self._set_note(self.tr("Could not read the data of the app."), warns=True)
        else:
            self.undo_requested.emit(work.result)

    # The start and the history

    def load(self, *, lacks_key: bool) -> None:
        """Say what a restore at this start has done."""
        self._lacks_key = lacks_key
        failure = restore.take_failure(self._folder)
        self._result = restore.last_result(self._folder)
        if self._result is not None and not self._result.is_new and not self._result.can_undo:
            self._result = None
        if failure is not None:
            # The log was not open yet when it happened.
            log.warning("The restore at this start failed (%s)", failure)
            self._show_failure(failure)
        elif self._result is not None and self._result.is_new:
            restore.mark_seen(self._folder)
            self._reveals = True
            self.result_found.emit()
        self.changed.emit()

    @Slot(result=bool)
    def take_reveal(self) -> bool:
        """Whether the settings should show the result now. True only once."""
        reveals, self._reveals = self._reveals, False
        return reveals

    def _show_failure(self, failure: Failure) -> None:
        reasons = {
            "space": self.tr("The disk is full."),
            "stopped": self.tr("The app was closed before it was done."),
            "other": self.tr("A file could not be written."),
        }
        stays = self.tr("All your data is as it was.")
        self._problem = {
            "title": self.tr("Could not restore the data"),
            "text": f"{reasons[failure]} {stays}",
        }
        self._show("problem")

    @property
    def has_copies(self) -> bool:
        return restore.has_copies(self._folder)

    def forget_copies(self) -> None:
        """The copies for an undo hold the old history too."""
        self._result = None
        if restore.forget_copies(self._folder):
            self.changed.emit()
        else:
            self._set_note(
                self.tr(
                    "Another program holds the copy of the data from before the restore. "
                    "It is deleted at the next start."
                ),
                warns=True,
            )

    # Work

    @Slot()
    def cancel(self) -> None:
        """Close the dialog. Work that is not finished leaves nothing behind."""
        if self._work is not None:
            self._work.cancelled.set()
        elif self._stage != "work":
            self._copy = None
            self._show("")

    def _start[T](
        self, work: Callable[[_Work[T]], T], done: Callable[[_Work[T]], None], title: str
    ) -> None:
        # Told together with the new stage.
        self._note, self._note_warns, self._note_action = "", False, ""
        self._share = 0.0
        self._title = title
        self._work = running = _Work(work, self)
        self._running.add(running)
        running.progress.connect(self._set_progress)
        running.finished.connect(partial(self._finished, running, done))
        self._show("work")
        self.progress_changed.emit()
        running.start()

    def _finished[T](self, work: _Work[T], done: Callable[[_Work[T]], None]) -> None:
        if work not in self._running:
            return
        work.wait()
        self._running.discard(work)
        self._work = None
        done(work)
        work.deleteLater()

    @Slot(float)
    def _set_progress(self, share: float) -> None:
        self._share = share
        self.progress_changed.emit()

    def wait(self) -> None:
        """Join the thread before the app ends."""
        for work in tuple(self._running):
            work.cancelled.set()
            work.wait()
        if self._running and not self.restarts:
            # It could have been the preparation of a restore.
            restore.withdraw(self._folder)

    def _show(self, stage: Stage) -> None:
        self._stage = stage
        self.changed.emit()

    def _set_note(self, text: str, *, warns: bool = False, action: Action = "") -> None:
        self._note, self._note_warns, self._note_action = text, warns, action
        self.changed.emit()


def _day(time: datetime) -> QDate:
    day = time.astimezone()
    return QDate(day.year, day.month, day.day)


def _is_full(error: Exception | None) -> bool:
    return isinstance(error, OSError) and error.errno == errno.ENOSPC
