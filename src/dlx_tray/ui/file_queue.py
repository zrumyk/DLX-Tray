"""Translate several files one after the other, each with its own state (ADR-089)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from itertools import count
from pathlib import Path
from time import monotonic
from typing import Any, Literal

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QCoreApplication,
    QLocale,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QTimer,
    Signal,
    Slot,
)

from dlx_tray.core.models import (
    CloudEditorialCheckError,
    CloudQuotaExceededError,
    FreeLimitPause,
    Language,
    ProviderUnavailableError,
    RateLimitedError,
    TranslationError,
)
from dlx_tray.core.pipeline import FailureAction
from dlx_tray.core.retry import whole_seconds
from dlx_tray.fileio.translation import FILE_SUFFIXES, SourceFile, SourceOverwriteError
from dlx_tray.services.recovery import write_beside_others
from dlx_tray.ui.ai_cost import JobCost
from dlx_tray.ui.explorer import select_in_explorer
from dlx_tray.ui.failure_text import reason_for
from dlx_tray.ui.notes_controller import describe_notes
from dlx_tray.ui.opened_file import (
    OpenedFile,
    describe_left,
    describe_pictures_left,
    describe_size,
    file_kind,
    open_failure_text,
)
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.recovery_controller import Recovery
from dlx_tray.ui.workers import FileIOWorker, FileJobResult, TranslationWorker

log = logging.getLogger(__name__)

MAX_FILES = 50
MAX_BYTES = 300 * 1024 * 1024
# How often one part is asked for again after a limit, before the queue stops by itself.
_MAX_PAUSES = 3
# Used if neither the server nor the app knows when the limit ends.
_PAUSE_SECONDS = 30.0
_MAX_SILENT_FILES = 2

type State = Literal[
    "opening",
    "waiting",
    # It has only images, and the user does not want them translated.
    "wordless",
    "images",
    "working",
    "paused",
    "stopping",
    "done",
    "saved",
    "failed",
    "cancelled",
    # The app cannot read it.
    "bad",
]
type Languages = tuple[Language, Language]
type MakeWorker = Callable[[SourceFile], TranslationWorker | None]


@dataclass(eq=False, slots=True)
class _Entry:
    path: Path
    size: int
    key: int
    state: State = "opening"
    source: SourceFile | None = None
    characters: int = 0
    # The length of every paragraph.
    lengths: tuple[int, ...] = ()
    # What AI has cost for it, with every try.
    costs: list[JobCost] = field(default_factory=list)
    # Why it failed or cannot be read.
    problem: str = ""
    share: float = 0.0
    result: FileJobResult | None = None
    # What the translation was made with.
    languages: Languages | None = None
    with_pictures: bool = False
    # The copy that survives the end of the app.
    copy: str = ""
    saved: Path | None = None


@dataclass(slots=True)
class _Saved:
    """What a thread has written, and what it could not write."""

    paths: dict[int, Path] = field(default_factory=dict)
    # The names that were taken, with the ones that were used.
    renamed: list[tuple[str, str]] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)


def _count_notes(entry: _Entry) -> int:
    annotations = entry.result.preview.annotations if entry.result is not None else None
    return sum(len(segment.notes) for segment in annotations.segments) if annotations else 0


class _Rows(QAbstractListModel):
    ROLES = (
        "kept",
        "key",
        "kind",
        "name",
        "details",
        "state_name",
        "words",
        "share",
        "outdated",
        "notes",
    )

    def __init__(self, queue: FileQueue) -> None:
        super().__init__(queue)
        self._queue = queue

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._queue.entries)

    def roleNames(self) -> dict[int, QByteArray]:
        first = Qt.ItemDataRole.UserRole
        return {first + n: QByteArray(name.encode()) for n, name in enumerate(self.ROLES)}

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        number = role - Qt.ItemDataRole.UserRole
        if not index.isValid() or not 0 <= number < len(self.ROLES):
            return None
        return self._queue.describe(self._queue.entries[index.row()])[self.ROLES[number]]


class FileQueue(QObject):
    # The list, the state of a file or a message changed.
    changed = Signal()
    # A finished translation would be lost. The keys of its rows.
    discard_requested = Signal(object)
    # Whether saving all of them ended without a failure.
    save_ended = Signal(bool)

    def __init__(
        self,
        operations: Operations,
        recovery: Recovery | None,
        suggest_name: Callable[[Path, str], str],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self._recovery = recovery
        self._suggest_name = suggest_name
        self._cooldown_deadline: Callable[[], float] = lambda: 0.0
        self.entries: list[_Entry] = []
        self._rows = _Rows(self)
        self._keys = count(1)
        self._make_worker: MakeWorker | None = None
        self._languages: Languages = (Language.AUTO, Language.UK)
        # The pair that is chosen on the page now.
        self._chosen: Languages | None = None
        self._translates_pictures = False
        self._worker: TranslationWorker | FileIOWorker | None = None
        # The file that is read or translated now.
        self._current: _Entry | None = None
        self._runs = False
        # Whether the service of the queue comes back soon, and whether the next file waits for it.
        self._service_returns: Callable[[], bool] = lambda: False
        self._holds = False
        # What becomes of the present file if its worker ends without a translation.
        self._outcome: State = "cancelled"
        self._pauses = 0
        self._silent = 0
        self._resume_at = 0.0
        # The requests of the job that wait for the end of a limit, with its time.
        self._callers: dict[int, float] = {}
        # How many images of the present file are read, of how many.
        self._read_pictures = (0, 0)
        # Whether the job ends the present pause and needs no answer.
        self._waits_itself = False
        self._note = ""
        self._note_warns = False
        self._note_action = ""
        self._stopped_by_limit = False
        self._names_file = False
        self._folder = Path()
        self._last_saved: Path | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._count_down)
        operations.stopped.connect(self._go_on)
        operations.cancelled.connect(self._operation_cancelled)
        operations.busy_changed.connect(self.changed)
        self._cancels_one = False

    def set_cooldown(self, deadline: Callable[[], float]) -> None:
        self._cooldown_deadline = deadline

    # State for QML

    @qt_property(QObject)
    def rows(self) -> QObject:
        return self._rows

    @qt_property(bool, notify=changed)
    def active(self) -> bool:
        return bool(self.entries)

    @qt_property(int, notify=changed)
    def total(self) -> int:
        return len(self.entries)

    @qt_property(bool, notify=changed)
    def running(self) -> bool:
        return self._runs

    @property
    def holds(self) -> bool:
        """Whether the next file waits for the service. Nothing is busy then."""
        return self._holds

    @qt_property(int, notify=changed)
    def waiting(self) -> int:
        """How many files the next start would translate."""
        return sum(entry.state == "waiting" for entry in self.entries)

    @qt_property(bool, notify=changed)
    def has_results(self) -> bool:
        return any(entry.result is not None for entry in self.entries)

    @qt_property(bool, notify=changed)
    def finished(self) -> bool:
        """Whether nothing is left to translate and something was translated."""
        return not self._runs and self.has_results and not self.waiting

    @property
    def folder(self) -> Path | None:
        """The folder of the first translated file."""
        return next((item.path.parent for item in self.entries if item.result is not None), None)

    @property
    def unsaved(self) -> bool:
        return any(entry.state == "done" for entry in self.entries)

    @property
    def unsaved_names(self) -> list[str]:
        return [entry.path.name for entry in self.entries if entry.state == "done"]

    @qt_property(bool, notify=changed)
    def can_save(self) -> bool:
        return self.has_results and not self._operations.is_busy

    @qt_property(bool, notify=changed)
    def stopped(self) -> bool:
        """The queue has given up because DLX does not answer, and the rest still waits."""
        return self._stopped_by_limit and not self._runs and self.waiting > 0

    @qt_property(str, notify=changed)
    def note(self) -> str:
        return self._note

    @qt_property(bool, notify=changed)
    def note_warns(self) -> bool:
        return self._note_warns

    @qt_property(str, notify=changed)
    def note_action(self) -> str:
        """What the button beside the message does: `folder`, `show` or nothing."""
        return self._note_action

    def describe(self, entry: _Entry) -> dict[str, object]:
        """The roles of a row."""
        if entry.source is None:
            details = describe_size(entry.size)
        else:
            details = self.tr("Characters: {count}").format(count=self._number(entry.characters))
            if entry.result is not None and entry.result.pictures is not None:
                details += "  ·  " + self.tr("images: {number} of {total}").format(
                    number=entry.result.pictures.translated, total=entry.source.picture_count
                )
            elif entry.source.picture_count:
                details += "  ·  " + self.tr("images: {count}").format(
                    count=entry.source.picture_count
                )
            if entry.source.left:
                left = sum(count for _kind, count in entry.source.left)
                details += "  ·  " + self.tr("Left in the original language: {count}").format(
                    count=left
                )
        percent = int(100 * entry.share)
        words = {
            "opening": self.tr("Opening…"),
            "waiting": self.tr("Waiting"),
            "wordless": self.tr("Only images. Tick “Translate images”."),
            "images": self.tr("Reading images: {number} of {total}").format(
                number=self._read_pictures[0], total=self._read_pictures[1]
            ),
            "working": self.tr("Translating… {percent}%").format(percent=percent),
            "paused": self.tr("Paused by the limit, {percent}%").format(percent=percent),
            "stopping": self.tr("Cancelling…"),
            "done": self.tr("Translated, not saved"),
            "saved": self.tr("Saved"),
            "cancelled": self.tr("Cancelled"),
        }.get(entry.state, entry.problem)
        if entry.costs:
            cost = self._cost_words(entry, JobCost.total(entry.costs))
            words = " · ".join(filter(None, (words, cost)))
        return {
            "key": entry.key,
            "kind": file_kind(entry.path.suffix),
            "name": entry.path.name,
            "details": details,
            "state_name": entry.state,
            "words": words,
            "share": entry.share,
            "outdated": self._is_outdated(entry),
            # Something in it was left as it is, and the reasons can be shown.
            "kept": bool(self.kept_parts(entry.key)),
            # The number of notes by AI.
            "notes": _count_notes(entry),
        }

    @staticmethod
    def _cost_words(entry: _Entry, cost: JobCost) -> str:
        if entry.state in ("done", "saved"):
            return cost.text
        if entry.state == "working" and cost.working == "paid":
            translate = QCoreApplication.translate
            return " · ".join(filter(None, (translate("AiWork", "paid key"), cost.settled)))
        # A free file says nothing before its end. Money is named as soon as it is spent.
        return cost.amount

    @qt_property(str, notify=changed)
    def cost(self) -> str:
        """What AI has cost for all files of the list together."""
        return JobCost.total(cost for entry in self.entries for cost in entry.costs).amount

    @property
    def lengths(self) -> tuple[tuple[int, ...], ...]:
        """The paragraphs of every file that waits."""
        return tuple(entry.lengths for entry in self.entries if entry.state == "waiting")

    def _is_outdated(self, entry: _Entry) -> bool:
        """Whether a saved translation was made with other choices than the ones of the page."""
        if entry.state != "saved" or entry.source is None:
            return False
        other_pictures = entry.with_pictures != self._translates_pictures
        return (
            self._chosen not in (None, entry.languages)
            or (other_pictures and bool(entry.source.pictures))
        ) and self._can_wait(entry)

    def kept_parts(self, key: int) -> list[dict[str, object]]:
        """What a translated file still has in its own language, with the reasons."""
        entry = self._entry(key)
        if entry is None or entry.source is None or entry.result is None:
            return []
        pictures = entry.result.pictures
        return describe_left(entry.source) + (
            describe_pictures_left(entry.source, pictures) if pictures is not None else []
        )

    @Slot(int, result="QVariantList")
    def notes_of(self, key: int) -> list[dict[str, object]]:
        """The notes of AI for a translated file of the list."""
        entry = self._entry(key)
        if entry is None or entry.result is None:
            return []
        return describe_notes(entry.result.preview.annotations)

    def _can_wait(self, entry: _Entry) -> bool:
        return self._translates_pictures or bool(entry.source and entry.source.segments)

    @qt_property(bool, notify=changed)
    def has_pictures(self) -> bool:
        return any(entry.source and entry.source.picture_count for entry in self.entries)

    @property
    def waits_with_pictures(self) -> bool:
        """Whether a file that is still to be translated has images."""
        return any(
            entry.source and entry.source.picture_count
            for entry in self.entries
            if entry.state == "waiting"
        )

    def set_pictures(self, translates: bool) -> None:
        """Files with nothing but images wait only if their images are translated."""
        self._translates_pictures = translates
        for entry in self.entries:
            if entry.state in ("waiting", "wordless"):
                entry.state = "waiting" if self._can_wait(entry) else "wordless"
            self._update(entry)

    def set_languages(self, languages: Languages) -> None:
        self._chosen = languages
        for entry in self.entries:
            if entry.state == "saved":
                self._update(entry)

    @property
    def is_waiting(self) -> bool:
        """Whether its status matters more than a wait of the job."""
        return self._current is not None and self._current.state in ("paused", "stopping")

    @property
    def status(self) -> str:
        """What the status line says while the queue runs."""
        entry = self._current
        if entry is None or entry.state == "opening":
            return ""
        if entry.state == "stopping":
            return self.tr("Cancelling…")
        if entry.state == "paused":
            return self.tr("Request limit: the queue goes on in {seconds} s").format(
                seconds=max(1, whole_seconds(self._resume_at - monotonic()))
            )
        return self._position

    def _number(self, value: int) -> str:
        return QLocale().toString(value)

    def _entry(self, key: int) -> _Entry | None:
        return next((entry for entry in self.entries if entry.key == key), None)

    def _update(self, entry: _Entry | None) -> None:
        if entry is not None and entry in self.entries:
            row = self._rows.index(self.entries.index(entry))
            self._rows.dataChanged.emit(row, row)
        self.changed.emit()

    def _say(self, text: str, *, warns: bool = False, action: str = "") -> None:
        self._note, self._note_warns, self._note_action = text, warns, action

    # Add and remove

    def add(self, paths: Sequence[Path]) -> None:
        """Take the files that the app can read, and say which ones it did not take."""
        if self._operations.is_busy:
            return
        if self._holds:
            # They would be sent without a click.
            return
        known = {entry.path for entry in self.entries}
        size = sum(entry.size for entry in self.entries)
        added: list[_Entry] = []
        refused: list[Path] = []
        too_many = False
        for path in paths:
            if path in known:
                continue
            if path.suffix.lower() not in FILE_SUFFIXES or path.is_dir():
                refused.append(path)
                continue
            try:
                length = path.stat().st_size
            except OSError:
                length = 0
            if len(self.entries) + len(added) >= MAX_FILES or size + length > MAX_BYTES:
                too_many = True
                continue
            size += length
            added.append(_Entry(path, length, next(self._keys)))
        notes = []
        if refused:
            kinds = ", ".join(sorted({path.suffix.lower() or path.name for path in refused}))
            notes.append(
                self.tr("Not added: {count}. The app cannot read {formats}.").format(
                    count=len(refused), formats=kinds
                )
            )
        if too_many:
            notes.append(
                self.tr(
                    "Not all files were added: up to {files} files and {size} MB fit at once. "
                    "Add the others later."
                ).format(files=MAX_FILES, size=MAX_BYTES // 1024**2)
            )
        self._say(" ".join(notes), warns=bool(notes))
        if added:
            first = len(self.entries)
            self._rows.beginInsertRows(QModelIndex(), first, first + len(added) - 1)
            self.entries += added
            self._rows.endInsertRows()
        self.changed.emit()
        self._go_on(None)

    @Slot(int)
    def remove(self, key: int) -> None:
        """The cross of a row: cancel the file that is translated, or take another one away."""
        entry = self._entry(key)
        if entry is None:
            return
        if entry is self._current:
            if entry.state in ("images", "working", "paused"):
                self._cancels_one = True
                self._operations.cancel()
                self._cancels_one = False
        elif entry.state == "done":
            self.discard_requested.emit([key])
        else:
            self.discard([key])

    @Slot()
    def clear(self) -> None:
        """Empty the list, after a question if a translation would be lost."""
        if self._operations.is_busy:
            return
        if self.unsaved:
            self.discard_requested.emit(None)
        else:
            self.discard()

    def discard(self, keys: Sequence[int] | None = None) -> None:
        """Take rows away, all of them without keys, and the copies of their translations too."""
        for entry in list(self.entries):
            if (keys is not None and entry.key not in keys) or entry is self._current:
                continue
            row = self.entries.index(entry)
            self._rows.beginRemoveRows(QModelIndex(), row, row)
            self.entries.remove(entry)
            self._rows.endRemoveRows()
            self._forget_copy(entry)
        if self._holds and not self.waiting:
            self._runs = self._holds = False
        if not self.entries:
            self._say("")
        self.changed.emit()

    def forget_copies(self) -> None:
        for entry in self.entries:
            self._forget_copy(entry)

    def _forget_copy(self, entry: _Entry) -> None:
        if entry.copy and self._recovery is not None:
            self._recovery.drop_also(entry.copy)
        entry.copy = ""

    # Work

    def start(
        self,
        make_worker: MakeWorker,
        languages: Languages,
        service_returns: Callable[[], bool] = lambda: False,
    ) -> None:
        """Translate every waiting file with the languages and the glossaries of now."""
        if self._operations.is_busy or not self.waiting:
            return
        self._make_worker, self._languages = make_worker, languages
        self._service_returns = service_returns
        self._runs = True
        self._stopped_by_limit = False
        self._silent = 0
        self._say("")
        self.changed.emit()
        self._go_on(None)

    @Slot(int)
    def wait_again(self, key: int) -> None:
        """Put a failed or cancelled file back into the queue."""
        entry = self._entry(key)
        if (
            entry is not None
            and entry.source is not None
            and (entry.state in ("failed", "cancelled") or self._is_outdated(entry))
        ):
            entry.state = "waiting" if self._can_wait(entry) else "wordless"
            entry.problem, entry.share = "", 0.0
            # The old translation is saved, and the next one can have another language.
            entry.result = entry.saved = None
            self._update(entry)

    @Slot()
    def cancel_all(self) -> None:
        self.halt()
        # While the list waits for its service, another page can work.
        if self._current is not None:
            self._operations.cancel()

    def halt(self) -> None:
        """Start no other file. The present one ends by itself or with its cancellation."""
        self._runs = self._holds = False
        self.changed.emit()
        for entry in list(self.entries):
            if entry.state == "opening" and entry is not self._current:
                # Nobody knows yet what is in it.
                self.discard([entry.key])

    @Slot()
    def _operation_cancelled(self) -> None:
        # Not only the button of the queue cancels, but also an exit of the app.
        entry = self._current
        if entry is None:
            return
        self._timer.stop()
        if entry.state in ("images", "working", "paused"):
            # The server can still take its time to answer.
            entry.state = "stopping"
            self._update(entry)
        if not self._cancels_one:
            self.halt()

    def service_changed(self) -> None:
        """Begin with the file that waited for the service."""
        if self._holds:
            self._go_on(None)

    @Slot(object)
    def _go_on(self, worker: object) -> None:
        """Begin with the next file as soon as the one before is over."""
        if worker is not None:
            if worker is self._worker:
                self._worker = self._current = None
            elif self._current is not None:
                return
        if self._operations.is_busy:
            return
        entry = next((entry for entry in self.entries if entry.state == "opening"), None)
        if entry is not None:
            self._open(entry)
            return
        if self._runs:
            entry = next((entry for entry in self.entries if entry.state == "waiting"), None)
            if entry is not None:
                self._holds = self._service_returns()
                if self._holds:
                    # The status line names the service now, not the file before.
                    self.changed.emit()
                else:
                    self._translate(entry)
                return
            self._runs = False
        self.changed.emit()

    def _open(self, entry: _Entry) -> None:
        self._current = entry
        self._worker = worker = FileIOWorker(partial(OpenedFile.read, entry.path))
        worker.finished.connect(self._opened)
        worker.failed.connect(self._not_opened)
        self._operations.start(worker, self.tr("Opening file…"), cancellable=False)

    @Slot(object)
    def _opened(self, opened: OpenedFile) -> None:
        entry = self._current
        if entry is not None:
            entry.source, entry.characters = opened.source, opened.characters
            entry.lengths = opened.lengths
            entry.state = "waiting" if self._can_wait(entry) else "wordless"
            self._update(entry)

    @Slot(object)
    def _not_opened(self, error: type[Exception]) -> None:
        entry = self._current
        if entry is not None:
            entry.state, entry.problem = "bad", open_failure_text(error)
            self._update(entry)

    def _translate(self, entry: _Entry) -> None:
        assert entry.source is not None and self._make_worker is not None
        worker = self._make_worker(entry.source)
        if worker is None:
            self._runs = False
            self._say(self.tr("The queue has stopped, because the connection is lost."), warns=True)
            self.changed.emit()
            return
        self._current, self._worker = entry, worker
        self._outcome, self._pauses = "cancelled", 0
        self._callers.clear()
        entry.state, entry.share, entry.problem = "working", 0.0, ""
        entry.languages = self._languages
        entry.with_pictures = self._translates_pictures
        if worker.cost is not None:
            entry.costs.append(worker.cost)
            worker.request_reported.connect(self._request_changed)
        worker.pictures_read.connect(self._show_reading)
        worker.progress.connect(self._show_progress)
        worker.retry_wait_started.connect(self._wait_started)
        worker.retry_wait_finished.connect(self._wait_finished)
        worker.chunk_failed.connect(self._part_failed)
        worker.finished.connect(self._translated)
        worker.failed.connect(self._broken)
        self._update(entry)
        self._operations.start(worker, self._position, cancellable=True)

    @property
    def _position(self) -> str:
        entry = self._current
        number = self.entries.index(entry) + 1 if entry in self.entries else 1
        return self.tr("File {number} of {total}").format(number=number, total=len(self.entries))

    @Slot()
    def _request_changed(self) -> None:
        if self._current is not None:
            self._update(self._current)

    @Slot(int, int)
    def _show_reading(self, number: int, total: int) -> None:
        entry = self._current
        if entry is None or entry.state not in ("working", "images"):
            return
        self._read_pictures = (number, total)
        reads = number < total
        entry.state = "images" if reads else "working"
        entry.share = number / total if reads else 0.0
        self._operations.report(number, total, self._position)
        self._update(entry)

    @Slot(int, int, str)
    def _show_progress(self, processed: int, total: int, _text: str) -> None:
        entry = self._current
        if entry is None:
            return
        share = processed / total if total else 0.0
        if share > entry.share:
            # An answer has come, so the limit is over.
            self._pauses = 0
        entry.share = share
        self._operations.report(processed, total, self._position)
        self._update(entry)

    @Slot(object, float, object)
    def _wait_started(
        self, caller: int, deadline: float, error_type: type[TranslationError]
    ) -> None:
        """The job itself waits for the end of a limit before it asks for the part again."""
        entry, worker = self._current, self._worker
        if entry is None or not isinstance(worker, TranslationWorker):
            return
        if not issubclass(error_type, RateLimitedError):
            return
        others, self._callers[caller] = bool(self._callers), deadline
        if others and entry.state == "paused":
            # Another request of the same file waits too.
            self._resume_at = min(self._callers.values())
        elif entry.state == "working" and self._outcome != "waiting":
            # The pauses of the free Gemini key are planned, however many a long file needs.
            self._pauses += not issubclass(error_type, FreeLimitPause)
            if self._pauses > _MAX_PAUSES:
                self._outcome = "waiting"
                self._give_up(waits=True)
                worker.cancel()
                return
            self._resume_at = deadline
            self._waits_itself = True
            entry.state = "paused"
            self._timer.start()
        self._update(entry)

    @Slot(object)
    def _wait_finished(self, caller: int) -> None:
        self._callers.pop(caller, None)
        entry = self._current
        if self._callers:
            self._resume_at = min(self._callers.values())
        elif entry is not None and entry.state == "paused" and self._waits_itself:
            self._timer.stop()
            entry.state = "working"
            self._update(entry)

    @Slot(object, int)
    def _part_failed(self, error: TranslationError, _count: int) -> None:
        """Answer in the place of the dialog, so one file never holds up the others."""
        entry, worker = self._current, self._worker
        if entry is None or not isinstance(worker, TranslationWorker):
            return
        if entry.state == "stopping":
            # The user was quicker, and the cancellation has answered the job.
            return
        if isinstance(error, RateLimitedError):
            self._pauses += 1
            if self._pauses <= _MAX_PAUSES:
                wait = error.retry_after or 0.0
                known = max(self._cooldown_deadline(), monotonic() + wait)
                self._resume_at = known if known > monotonic() else monotonic() + _PAUSE_SECONDS
                self._waits_itself = False
                entry.state = "paused"
                self._timer.start()
                self._count_down()
                return
            self._give_up(waits=True)
            self._outcome = "waiting"
        else:
            self._outcome, entry.problem = "failed", reason_for(error)
            silent = isinstance(error, ProviderUnavailableError | CloudEditorialCheckError)
            self._silent = self._silent + 1 if silent else 0
            if isinstance(error, CloudQuotaExceededError):
                # The next file would meet the same limit.
                self._give_up(why=entry.problem)
            elif self._silent >= _MAX_SILENT_FILES:
                self._give_up()
        worker.answer_failure(FailureAction.CANCEL)

    def _give_up(self, *, waits: bool = False, why: str = "") -> None:
        """The other files would fail in the same way."""
        self._runs = False
        self._stopped_by_limit = True
        self._say(
            (why or self.tr("The translation service does not answer, so the queue has stopped."))
            + (" " + self.tr("The other files still wait.") if waits or self.waiting else ""),
            warns=True,
        )

    @Slot()
    def _count_down(self) -> None:
        entry, worker = self._current, self._worker
        if entry is None or entry.state != "paused" or not isinstance(worker, TranslationWorker):
            self._timer.stop()
            return
        if self._waits_itself or self._resume_at > monotonic():
            self._operations.report(self._operations.value, self._operations.maximum, self.status)
            self._update(entry)
            return
        self._timer.stop()
        entry.state = "working"
        self._operations.report(self._operations.value, self._operations.maximum, self._position)
        self._update(entry)
        worker.answer_failure(FailureAction.CONTINUE)

    @Slot(object)
    def _translated(self, result: FileJobResult) -> None:
        entry = self._current
        if entry is None:
            return
        self._timer.stop()
        if result.translations is None:
            entry.state = self._outcome
            if entry.state != "failed":
                entry.share = 0.0
        else:
            self._silent = 0
            entry.state, entry.result, entry.share = "done", result, 1.0
            entry.saved = None
            self._keep_copy(entry)
        self._update(entry)

    @Slot()
    def _broken(self) -> None:
        entry = self._current
        if entry is not None:
            self._timer.stop()
            entry.state = self._outcome if self._outcome != "cancelled" else "failed"
            if entry.state == "failed":
                entry.problem = entry.problem or self.tr("The translation failed.")
            self._update(entry)

    def _keep_copy(self, entry: _Entry) -> None:
        source = entry.source
        if self._recovery is None or source is None:
            return
        suffix = _suffixes(entry)[0]
        entry.copy = self._recovery.keep_also(
            self._suggest_name(entry.path, suffix), entry.path, partial(_write, entry)
        )

    # Save

    def suggested(self, key: int) -> tuple[Path, tuple[str, ...]]:
        """The path for the file dialog, and the formats that the file can have."""
        entry = self._entry(key)
        if entry is None or entry.source is None:
            return Path(), ()
        suffixes = _suffixes(entry)
        return entry.path.with_name(self._suggest_name(entry.path, suffixes[0])), suffixes

    def save_one(self, key: int, destination: Path, extension: str = "") -> None:
        """Save to a path from a file dialog. The extension applies when the path has none."""
        entry = self._entry(key)
        if entry is None or entry.result is None or entry.source is None or not self.can_save:
            return
        suffixes = _suffixes(entry)
        # The dialog asked about the entered name, but not about the one with the extension.
        asked = bool(destination.suffix)
        if not asked:
            destination = destination.with_suffix(extension or suffixes[0])
        if destination.suffix.lower() not in suffixes:
            self._say(
                self.tr("Choose a supported file extension ({extensions}).").format(
                    extensions=", ".join(suffixes)
                ),
                warns=True,
            )
            self.changed.emit()
            return

        def save() -> _Saved:
            if asked:
                _write(entry, destination)
                return _Saved({entry.key: destination})
            path = write_beside_others(destination.parent, destination.name, partial(_write, entry))
            return _Saved({entry.key: path})

        self._names_file = True
        self._save(save)

    def save_all(self, folder: Path) -> None:
        """Write every translation that is not saved, or all of them again."""
        if not self.can_save:
            self.save_ended.emit(False)
            return
        entries = [entry for entry in self.entries if entry.state == "done"] or [
            entry for entry in self.entries if entry.state == "saved"
        ]
        names = {
            entry.key: self._suggest_name(entry.path, _suffixes(entry)[0])
            for entry in entries
            if entry.source is not None
        }

        def save() -> _Saved:
            saved = _Saved()
            for entry in entries:
                name = names[entry.key]
                # One file that cannot be written must not keep the others here.
                try:
                    path = write_beside_others(folder, name, partial(_write, entry))
                except (OSError, ValueError) as exc:
                    log.warning("Could not save a translated file (%s)", type(exc).__name__)
                    saved.failed.append(entry.key)
                else:
                    saved.paths[entry.key] = path
                    if path.name != name:
                        saved.renamed.append((name, path.name))
            return saved

        self._names_file = False
        self._folder = folder
        self._save(save)

    def _save(self, save: Callable[[], _Saved]) -> None:
        self._say("")
        self._worker = worker = FileIOWorker(save)
        worker.finished.connect(self._show_saved)
        worker.failed.connect(self._show_not_saved)
        self._operations.start(worker, self.tr("Saving translation…"), cancellable=False)
        self.changed.emit()

    @Slot(object)
    def _show_saved(self, saved: _Saved) -> None:
        self._last_saved = next(reversed(saved.paths.values()), self._last_saved)
        for entry in self.entries:
            path = saved.paths.get(entry.key)
            if path is not None:
                entry.state, entry.saved = "saved", path
                self._forget_copy(entry)
                self._update(entry)
        if not self._names_file:
            self._describe_folder(saved)
        self.changed.emit()
        self.save_ended.emit(not saved.failed)

    def _describe_folder(self, saved: _Saved) -> None:
        folder = self._folder.name or str(self._folder)
        if not saved.paths:
            self._say(
                self.tr(
                    "No files can be written to “{folder}”. Nothing was saved, and the "
                    "translations are still here."
                ).format(folder=folder),
                warns=True,
                action="folder",
            )
            return
        words = [
            self.tr("Saved in “{folder}”: {count}.").format(folder=folder, count=len(saved.paths))
        ]
        if len(saved.renamed) == 1:
            old, new = saved.renamed[0]
            words.append(
                self.tr("“{old}” was already there, so the new one is “{new}”.").format(
                    old=old, new=new
                )
            )
        elif saved.renamed:
            words.append(
                self.tr("Names that were already there got a number: {count}.").format(
                    count=len(saved.renamed)
                )
            )
        if saved.failed:
            words.append(
                self.tr("Not saved: {count}. They are still here.").format(count=len(saved.failed))
            )
        self._say(
            " ".join(words),
            warns=bool(saved.failed),
            action="folder" if saved.failed else "show",
        )

    @Slot(object)
    def _show_not_saved(self, error: type[Exception]) -> None:
        self._say(
            self.tr("Choose a different name to keep the original file.")
            if issubclass(error, SourceOverwriteError)
            else self.tr("Could not save the translation. Check the destination and try again."),
            warns=True,
        )
        self.changed.emit()
        self.save_ended.emit(False)

    @Slot(int)
    def show_in_folder(self, key: int) -> None:
        """Mark a saved file in Explorer, or with 0 the last one that was saved."""
        entry = self._entry(key)
        path = entry.saved if entry is not None else self._last_saved
        if path is None:
            return
        try:
            if not path.exists():
                raise FileNotFoundError
            select_in_explorer(path)
        except OSError:
            self._say(self.tr("The saved file is no longer in its folder."), warns=True)
            self.changed.emit()


def _suffixes(entry: _Entry) -> tuple[str, ...]:
    assert entry.source is not None
    if entry.result is None:
        return entry.source.output_suffixes
    return entry.result.suffixes(entry.source)


def _write(entry: _Entry, destination: Path) -> None:
    source, result = entry.source, entry.result
    assert source is not None and result is not None and result.translations is not None
    source.save(
        destination,
        result.translations,
        hyperlink_budget=result.hyperlink_budget,
        pictures=result.picture_files(destination),
    )
