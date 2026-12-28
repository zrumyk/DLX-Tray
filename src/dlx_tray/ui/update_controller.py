"""Offer a newer version, and install it after a click."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QDateTime, QLocale, QObject, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from dlx_tray import __version__
from dlx_tray.services.updates import (
    Problem,
    Release,
    UpdateCancelledError,
    UpdateError,
    Updates,
    is_installed,
)
from dlx_tray.ui.qt_property import qt_property

log = logging.getLogger(__name__)

# The start of the app and its first translation come first.
FIRST_TICK_MS = 10_000
# Also the pause after an attempt without a connection.
TICK_MS = 60 * 60 * 1000
# A stage without its dialog would keep the app from closing.
DIALOG_MS = 2000
_MEGABYTE = 1024 * 1024


class _Worker(QThread):
    received = Signal(int)

    def __init__(self, work: Callable[[_Worker], object], parent: QObject) -> None:
        super().__init__(parent)
        self._work: Callable[[_Worker], object] | None = work
        self.cancel = Event()
        self.result: object = None
        self.problem: Problem | None = None

    def run(self) -> None:
        assert self._work is not None
        try:
            self.result = self._work(self)
        except UpdateCancelledError:
            self.cancel.set()
        except UpdateError as error:
            self.problem = error.problem
        except Exception as exc:
            log.warning("Update failed (%s)", type(exc).__name__)
            self.problem = Problem.UNEXPECTED
        finally:
            self._work = None


class UpdateController(QObject):
    """The state of the update for QML. `stage` names what the dialog shows.

    offer → download → starting, or error. Without a stage there is no dialog.
    """

    changed = Signal()
    progress_changed = Signal()
    announced = Signal(str)
    # The user wants the update. The shell asks about unsaved work, then calls `start`.
    requested = Signal()
    dismissed = Signal()
    setup_started = Signal()
    # The dialog of a stage is not in sight. The stage ends right after this.
    dialog_missing = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._updates: Updates | None = None
        self._language = "en"
        self._automatic = False
        self._worker: _Worker | None = None
        self._finished: Callable[[_Worker], None] | None = None
        self._manual = False
        self._checking = False
        self._problem: Problem | None = None
        # The dialog keeps its release while a check can find another one.
        self._offer: Release | None = None
        self._text_waits = False
        self._stage = ""
        self._received = 0
        self._stopped = False
        self._installed = is_installed()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self._timer.timeout.connect(self._tick)
        self._dialog_shown = False
        self._dialog_timer = QTimer(self)
        self._dialog_timer.setSingleShot(True)
        self._dialog_timer.timeout.connect(self._give_up_dialog)

    # Setup by app.py

    def set_source(self, updates: Updates, *, language: str, automatic: bool) -> None:
        self._updates = updates
        self._language = language
        self._automatic = automatic
        self._timer.start(FIRST_TICK_MS)
        self.changed.emit()

    def set_automatic(self, enabled: bool) -> None:
        self._automatic = enabled

    @Slot()
    def _tick(self) -> None:
        self._timer.setInterval(TICK_MS)
        updates = self._updates
        if updates is None or self._worker is not None or self._stage:
            return
        due = self._automatic and updates.is_due
        if not due and not updates.has_leftovers:
            return

        def work(worker: _Worker) -> object:
            updates.remove_leftovers()
            return updates.check(worker.cancel) if due else None

        self._start_worker(work, self._checked if due else lambda _worker: None)

    def stop(self) -> None:
        """End the work soon. `wait` must follow."""
        self._stopped = True
        self._timer.stop()
        self._dialog_timer.stop()
        if self._worker is not None:
            self._worker.cancel.set()

    def wait(self) -> None:
        self.stop()
        if self._worker is not None:
            self._worker.wait()

    def _start_worker(
        self, work: Callable[[_Worker], object], finished: Callable[[_Worker], None]
    ) -> None:
        assert self._worker is None
        self._worker = _Worker(work, self)
        self._finished = finished
        self._worker.received.connect(self._show_received)
        self._worker.finished.connect(self._worker_finished)
        self._worker.start()

    @Slot()
    def _worker_finished(self) -> None:
        worker, finished = self._worker, self._finished
        assert worker is not None and finished is not None
        worker.wait()
        self._worker = self._finished = None
        worker.deleteLater()
        if not self._stopped:
            finished(worker)
            self.changed.emit()

    # Check

    @Slot()
    def check(self) -> None:
        """Check now because the user asked."""
        updates = self._updates
        if updates is None or self._stage:
            return
        self._manual = True
        self._checking = True
        self._problem = None
        self.changed.emit()
        if self._worker is None:
            self._start_check(updates)
        elif self._finished != self._checked:
            # A cancelled download needs a moment to end.
            self._finished = lambda _worker: self._start_check(updates)
        # An automatic check that already runs gives the same answer.

    def _start_check(self, updates: Updates) -> None:
        self._start_worker(lambda worker: updates.check(worker.cancel), self._checked)

    def _checked(self, worker: _Worker) -> None:
        manual, self._manual, self._checking = self._manual, False, False
        if worker.problem is not None:
            # Only the user who asked hears about a failure.
            self._problem = worker.problem if manual else self._problem
        else:
            self._problem = None
        if manual:
            self.changed.emit()
            self.announced.emit(self.status)

    @qt_property(str, notify=changed)
    def available(self) -> str:
        """The newer version, or nothing."""
        release = self._updates.available if self._updates is not None else None
        return release.version if release is not None else ""

    @qt_property(bool, notify=changed)
    def can_check(self) -> bool:
        return self._updates is not None and not self._checking and not self._stage

    @qt_property(str, notify=changed)
    def status_kind(self) -> str:
        if self._checking:
            return "checking"
        if self._problem is not None:
            return "problem"
        if self.available:
            return "available"
        return "current" if self._updates and self._updates.succeeded_at else ""

    @qt_property(str, notify=changed)
    def status(self) -> str:
        """The result of the last check for the About page."""
        match self.status_kind:
            case "checking":
                return self.tr("Checking…")
            case "problem" if self._problem is Problem.OFFLINE:
                return self.tr("Could not reach GitHub. Check the connection.")
            case "problem" if self._problem is Problem.RATE_LIMITED:
                return self.tr("GitHub limits requests from your network. Try again in an hour.")
            case "problem":
                return self.tr("GitHub gave an unexpected answer. Try again later.")
            case "available":
                return self.tr("Version {version} is available").format(version=self.available)
            case "current":
                return self.tr("You have the latest version. {checked}").format(
                    checked=self._last_check()
                )
        return ""

    def _last_check(self) -> str:
        assert self._updates is not None and self._updates.succeeded_at is not None
        moment = QDateTime.fromSecsSinceEpoch(int(self._updates.succeeded_at))
        locale = QLocale.system()
        short = QLocale.FormatType.ShortFormat
        if moment.date() == QDateTime.currentDateTime().date():
            return self.tr("Checked today at {time}.").format(
                time=locale.toString(moment.time(), short)
            )
        return self.tr("Checked on {date}.").format(date=locale.toString(moment.date(), short))

    # Dialog

    @qt_property(bool, notify=changed)
    def installed(self) -> bool:
        return self._installed

    def offer(self, *, text_waits: bool) -> None:
        """Show what is new. `text_waits` warns about a text that a restart would lose."""
        release = self._updates.available if self._updates is not None else None
        if release is not None and not self._stage:
            self._text_waits = text_waits
            self._show_offer(release)

    def _show_offer(self, release: Release) -> None:
        self._offer = release
        self._set_stage("offer")

    def _set_stage(self, stage: str) -> None:
        self._stage = stage
        # This shows the dialog.
        self.changed.emit()
        self._watch_dialog()

    @Slot(bool)
    def set_dialog_shown(self, shown: bool) -> None:
        self._dialog_shown = shown
        self._watch_dialog()

    def _watch_dialog(self) -> None:
        # Once Setup starts, the app closes without an answer.
        if self._stopped or self._dialog_shown or self._stage in ("", "starting"):
            self._dialog_timer.stop()
        elif not self._dialog_timer.isActive():
            self._dialog_timer.start(DIALOG_MS)

    @Slot()
    def _give_up_dialog(self) -> None:
        self.dialog_missing.emit()
        self.dismiss()

    @qt_property(str, notify=changed)
    def stage(self) -> str:
        return self._stage

    @qt_property("QVariantMap", notify=changed)
    def dialog(self) -> dict[str, object]:
        """The texts of the dialog. Missing ones are not shown."""
        release = self._offer
        if release is None or not self._stage:
            return {}
        version = release.version
        texts: dict[str, object] = {}
        if self._stage == "offer":
            texts["title"] = self.tr("DLX Tray {version} is available").format(version=version)
            texts["details"] = self.tr("Installed: {version}").format(version=__version__)
            if release.installable:
                texts["details"] = self.tr(
                    "Installed: {version} · Size of the update: {size} MB"
                ).format(version=__version__, size=_megabytes(release.size))
            texts["points"] = release.notes.get(self._language) or release.notes.get("en", [])
            texts["link"] = self.tr("All changes on GitHub")
            if not self._installed:
                texts["message"] = self.tr(
                    "This copy was not installed with Setup. "
                    "Download the new version from the release page."
                )
                return texts
            if self._text_waits:
                texts["warning"] = self.tr(
                    "The text on the Text page is lost after the restart. "
                    "Copy it if you still need it."
                )
            texts["note"] = self.tr(
                "The installer has no digital signature of a publisher. Before it starts, "
                "DLX Tray compares the file with the checksum on GitHub."
            )
        elif self._stage == "error":
            assert self._problem is not None
            texts["title"], texts["message"] = self._describe(self._problem, release)
            if self._problem not in (Problem.OFFLINE, Problem.DISK):
                texts["link"] = self.tr("Release page")
            texts["can_retry"] = self._problem not in (
                Problem.NOT_INSTALLABLE,
                Problem.RATE_LIMITED,
            )
        else:
            texts["title"] = self.tr("Updating to {version}").format(version=version)
            texts["note"] = (
                self.tr("A window of the installer with its progress comes next.")
                if self._stage == "starting"
                else self.tr(
                    "You can minimize DLX Tray during the download. After the file is checked, "
                    "the app closes, updates and opens again."
                )
            )
        return texts

    def _describe(self, problem: Problem, release: Release) -> tuple[str, str]:
        match problem:
            case Problem.OFFLINE:
                return self.tr("Could not download the update"), self.tr(
                    "Check the internet connection and try again. DLX Tray {version} keeps working."
                ).format(version=__version__)
            case Problem.RATE_LIMITED:
                return self.tr("GitHub limits requests for now"), self.tr(
                    "Too many requests came from your network. Try again in an hour."
                )
            case Problem.UNEXPECTED:
                return self.tr("Could not download the update"), self.tr(
                    "GitHub gave an unexpected answer. Nothing was installed. Try again later."
                )
            case Problem.NOT_INSTALLABLE:
                return self.tr("This release cannot be installed from the app"), self.tr(
                    "GitHub has no installer or no checksum for it, so DLX Tray downloads nothing."
                )
            case Problem.MISMATCH:
                return self.tr("The file did not pass the check"), self.tr(
                    "The downloaded file does not match the checksum on GitHub. "
                    "It was removed and nothing was installed."
                )
            case Problem.DISK:
                return self.tr("Could not save the update file"), self.tr(
                    "Check that the disk has at least {size} MB of free space and try again."
                ).format(size=_megabytes(release.size))
            case Problem.BLOCKED:
                return self.tr("Could not start the installer"), self.tr(
                    "Windows or an antivirus may have blocked it. "
                    "DLX Tray was not closed and nothing has changed."
                )

    @qt_property(float, notify=progress_changed)
    def progress(self) -> float:
        size = self._offer.size if self._offer is not None else 0
        return self._received / size if size else 0.0

    @qt_property(str, notify=progress_changed)
    def progress_text(self) -> str:
        if self._stage == "starting":
            return self.tr("The file is checked. Starting the installer…")
        if self._offer is None or not self._received:
            return self.tr("Asking GitHub…")
        return self.tr("Downloaded: {received} of {size} MB").format(
            received=_megabytes(self._received), size=_megabytes(self._offer.size)
        )

    @Slot(int)
    def _show_received(self, received: int) -> None:
        self._received = received
        self.progress_changed.emit()

    @Slot()
    def request(self) -> None:
        if self._stage == "offer" and self._installed:
            self.requested.emit()

    @Slot()
    def open_page(self) -> None:
        if self._offer is not None:
            QDesktopServices.openUrl(QUrl(self._offer.page))

    @Slot()
    def dismiss(self) -> None:
        """Close the dialog, and stop a download that runs."""
        if self._stage not in ("offer", "download", "error"):
            return
        if self._stage == "download" and self._worker is not None:
            self._worker.cancel.set()
        self._problem = None
        self._set_stage("")
        self.dismissed.emit()

    @Slot()
    def start(self) -> None:
        """Download the offered version. Unsaved work was already asked about."""
        updates, offered = self._updates, self._offer
        if updates is None or offered is None or self._stage in ("download", "starting"):
            return
        self._problem = None
        self._received = 0
        self.progress_changed.emit()
        self._set_stage("download")
        if self._worker is None:
            self._start_download(updates, offered)
        else:
            # A cancelled download or a check needs a moment to end.
            self._manual = self._checking = False
            self._worker.cancel.set()
            self._finished = lambda _worker: self._start_download(updates, offered)

    def _start_download(self, updates: Updates, offered: Release) -> None:
        if self._stage != "download":
            return

        def work(worker: _Worker) -> tuple[Release, Path | None] | None:
            release = updates.check(worker.cancel)
            if release is None:
                return None
            if release.version != offered.version:
                return release, None
            return release, updates.download(release, worker.received.emit, worker.cancel)

        self._start_worker(work, partial(self._downloaded, updates))

    def _downloaded(self, updates: Updates, worker: _Worker) -> None:
        if self._stage != "download" or worker.cancel.is_set():
            # The next start removes a file that was finished at the last moment.
            return
        if worker.problem is not None:
            self._fail(worker.problem)
            return
        if worker.result is None:
            # The release was withdrawn.
            self.dismiss()
            return
        assert isinstance(worker.result, tuple)
        release, path = worker.result
        if path is None:
            # Something newer came out, so the user decides again.
            self._show_offer(release)
            self.announced.emit(str(self.dialog["title"]))
            return
        self._offer = release
        self._set_stage("starting")
        self.progress_changed.emit()
        self._start_worker(
            lambda worker: updates.start_setup(path, release, self._language, worker.cancel),
            self._launched,
        )

    def _launched(self, worker: _Worker) -> None:
        if worker.problem is not None:
            self._fail(worker.problem)
        else:
            self.setup_started.emit()

    def _fail(self, problem: Problem) -> None:
        self._problem = problem
        self._set_stage("error")


def _megabytes(size: int) -> int:
    return max(1, round(size / _MEGABYTE))
