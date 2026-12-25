"""Bring a backup into the profile at a start, before anything has opened its files (ADR-087).

`stage` leaves the checked file and a marker. The next start builds the new files, keeps copies of
the present ones, and exchanges them. Whatever ends it in between, the start after that puts the old
files back. The copies stay for a week, so the user can undo the restore.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Literal
from uuid import uuid4

from dlx_tray.config import LOCAL_PREFERENCES, Settings
from dlx_tray.core.models import GlossaryEntry
from dlx_tray.services import backup
from dlx_tray.services.backup import (
    GLOSSARIES,
    HISTORY,
    SETTINGS,
    Backup,
    BackupGlossary,
    Progress,
    no_progress,
)
from dlx_tray.services.glossary import GlossaryStore
from dlx_tray.services.history import HistoryEntry, create_database

log = logging.getLogger(__name__)

UNDO_DAYS = 7
_FOLDER = "restore"
_FILES = (SETTINGS, GLOSSARIES, HISTORY)
_MARKER = "marker.json"
_RESULT = "result.json"
_FAILURE = "failed.json"
_BACKUP = "backup.dlxbackup"
# The user has cleared the history, so the copies have to go as soon as possible.
_FORGOTTEN = "forgotten"
# The end of the app saves these, so they say nothing about a change by the user.
_PASSING = LOCAL_PREFERENCES | {"source_lang", "target_lang", "image_lang", "settings_version"}
# A virus scanner can hold a new file for a moment.
_PATIENCE = 3.0

type Mode = Literal["merge", "replace", "undo"]
type Failure = Literal["space", "stopped", "other"]


class MixedDataError(Exception):
    """Some files are new and some are old, and the old ones could not be put back."""


@dataclass(frozen=True, slots=True)
class Added:
    """What a restore has brought, and what was there already."""

    glossaries: int = 0
    saved: int = 0
    history: int = 0
    known_glossaries: int = 0
    known_saved: int = 0
    known_history: int = 0
    # The oldest entries of the history that its limit has left out.
    dropped: int = 0


@dataclass(frozen=True, slots=True)
class Result:
    mode: Mode
    time: datetime
    added: Added
    # The user has not seen it yet.
    is_new: bool
    can_undo: bool


# While the app runs


def stage(
    data_dir: Path,
    source: Path,
    mode: Mode,
    *,
    history_limit: int,
    progress: Progress = no_progress,
) -> None:
    """Ask the next start for a restore. Nothing else changes now.

    `progress` can raise `BackupCancelledError` until the marker stands.
    """
    area = data_dir / _FOLDER
    following = area / "next"
    if _is_finished(following):
        # The copies of the last restore still have to move, and an undo needs them.
        _sort(area)
    _delete(following)
    following.mkdir(parents=True)
    try:
        if mode != "undo":
            shutil.copyfile(source, following / _BACKUP)
            _flush(following / _BACKUP)
            # The file can have changed since it was shown.
            backup.read(following / _BACKUP, progress)
        progress(1.0)
        _write(following / _MARKER, _marker("waiting", mode=mode, history_limit=history_limit))
    except BaseException:
        _delete(following)
        raise


def stage_undo(data_dir: Path, *, history_limit: int) -> None:
    stage(data_dir, Path(), "undo", history_limit=history_limit)


def withdraw(data_dir: Path) -> None:
    """The app stays open, so the next start must not surprise anybody."""
    following = data_dir / _FOLDER / "next"
    # A finished restore can still wait there for its place, with the only copies.
    if not _is_finished(following):
        _delete(following)


def last_result(data_dir: Path) -> Result | None:
    folder = _last(data_dir)
    data = _read(folder / _RESULT)
    if data is None:
        return None
    try:
        return Result(
            data["mode"],
            datetime.fromisoformat(data["time"]),
            Added(**data["added"]),
            data["is_new"],
            _is_complete(folder, data),
        )
    except (KeyError, TypeError, ValueError):
        return None


def take_failure(data_dir: Path) -> Failure | None:
    """Why the last restore changed nothing. It is said only once."""
    path = data_dir / _FOLDER / _FAILURE
    data = _read(path)
    with suppress(OSError):
        path.unlink(missing_ok=True)
    reason = data.get("reason") if data is not None else None
    return reason if reason in ("space", "stopped", "other") else None


def mark_seen(data_dir: Path) -> None:
    path = _last(data_dir) / _RESULT
    data = _read(path)
    if data is not None and data.get("is_new"):
        # On a full disk it is shown once more.
        with suppress(OSError):
            _write(path, data | {"is_new": False})


def forget_copies(data_dir: Path) -> bool:
    """Delete the files from before the last restore, which also hold the old history.

    Return False if another program holds them. Nobody can go back to them then either, and the
    next start deletes them.
    """
    folder = _last(data_dir)
    try:
        (folder / _FORGOTTEN).touch()
        _drop_copies(folder, patience=0.0)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def has_copies(data_dir: Path) -> bool:
    folder = _last(data_dir)
    return (folder / "old").is_dir() and not (folder / _FORGOTTEN).exists()


def _is_complete(folder: Path, result: dict[str, Any]) -> bool:
    """Whether all files from before a restore are there. Half of them would delete the rest."""
    old = folder / "old"
    present = result["present"]
    return (
        result["mode"] != "undo"
        and old.is_dir()
        and not (folder / _FORGOTTEN).exists()
        and all((old / name).is_file() for name in present)
    )


def _drop_copies(folder: Path, *, patience: float | None = None) -> None:
    """At once out of reach, and then deleted as far as other programs allow it."""
    dropped = folder / "dropped"
    _delete(dropped)
    old = folder / "old"
    if old.is_dir():
        # A second name in case that something is still left under the first one.
        target = dropped if not dropped.exists() else folder / f"dropped-{uuid4().hex}"
        _patiently(lambda: old.rename(target), patience)
        _delete(target)


def _last(data_dir: Path) -> Path:
    """Where the last restore is, also if another program has kept its folder from moving."""
    area = data_dir / _FOLDER
    return area / "next" if _is_finished(area / "next") else area / "last"


def _is_finished(following: Path) -> bool:
    try:
        marker = _read_marker(following / _MARKER)
    except OSError:
        # Better an old folder too many than copies that are gone.
        return True
    return marker is not None and marker.get("state") == "finished"


def count_changes(data_dir: Path) -> int:
    """How many changes since the restore an undo would take away. New history would stay."""
    data = _read(_last(data_dir) / _RESULT)
    if data is None:
        return 0
    before, now = data["after"], _fingerprint(data_dir, data["files"])
    glossaries = before["glossaries"].items() ^ now["glossaries"].items()
    names = before["settings"].keys() | now["settings"].keys()
    return (
        len({number for number, _ in glossaries})
        + len(set(before["saved"]) ^ set(now["saved"]))
        + sum(before["settings"].get(name) != now["settings"].get(name) for name in names)
    )


def merged_history(
    present: Sequence[HistoryEntry], added: Sequence[HistoryEntry]
) -> tuple[HistoryEntry, ...]:
    """Both in the order of their time, and equal entries once."""
    found = {(entry.created_at, entry.key): entry for entry in (*added, *present)}
    return tuple(sorted(found.values(), key=lambda entry: entry.created_at))


# At a start


def carry_out(data_dir: Path, *, now: datetime | None = None) -> None:
    """Finish or take back what is waiting. Without a restore this is one look at a folder.

    Only `MixedDataError` leaves it, and then the app must not open the files.
    """
    area = data_dir / _FOLDER
    if not area.is_dir():
        return
    now = now or datetime.now(UTC)
    following = area / "next"
    try:
        marker = _read_marker(following / _MARKER)
    except OSError as exc:
        # It could say that the files are only half exchanged.
        raise MixedDataError(type(exc).__name__) from exc
    match marker["state"] if marker is not None else "":
        case "waiting":
            assert marker is not None
            _restore(data_dir, following, marker, now)
        case "building":
            _fail(data_dir, "stopped")
        case "exchanging":
            _fail(data_dir, "stopped", marker)
        case "finished":
            _finish(area)
        case _:
            # The app ended while it was still preparing the restore.
            _delete(following)
    result = last_result(data_dir)
    is_old = result is not None and now - result.time > timedelta(days=UNDO_DAYS)
    if is_old or (_last(data_dir) / _FORGOTTEN).exists():
        forget_copies(data_dir)


def _restore(data_dir: Path, following: Path, marker: dict[str, Any], now: datetime) -> None:
    path = following / _MARKER
    exchanging = None
    try:
        # A start that breaks here must not try it again and again.
        _write(path, marker | {"state": "building"})
        new, old = following / "new", following / "old"
        new.mkdir()
        old.mkdir()
        if marker["mode"] == "undo":
            added = _build_undo(data_dir, new)
        else:
            added = _build(data_dir, new, backup.read(following / _BACKUP), marker)
        files = [name for name in _FILES if (new / name).exists()]
        present = [name for name in files if _copy(data_dir / name, old / name)]
        for name in files:
            _flush(new / name)
        after = _fingerprint(new, files)
        exchanging = _marker("exchanging", files=files, present=present)
        _write(path, exchanging)
        for name in files:
            # SQLite would apply the journal of the old file to the new one.
            (data_dir / f"{name}-journal").unlink(missing_ok=True)
            _patiently(lambda name=name: (new / name).replace(data_dir / name))
        result = {
            "mode": marker["mode"],
            "time": now.isoformat(),
            "added": asdict(added),
            "is_new": True,
            "files": files,
            "present": present,
            "after": after,
        }
        _write(following / _RESULT, result)
        _write(path, _marker("finished"))
    except Exception as exc:
        log.warning("Could not restore the data (%s)", type(exc).__name__)
        full = isinstance(exc, OSError) and exc.errno == errno.ENOSPC
        # SQLite has its own words for it.
        full = full or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
        _fail(data_dir, "space" if full else "other", exchanging)
        return
    _finish(data_dir / _FOLDER)


def _go_back(data_dir: Path, following: Path, marker: dict[str, Any]) -> None:
    """Can be repeated after any interruption, because a moved copy is where it belongs."""
    try:
        for name in marker["files"]:
            copy = following / "old" / name
            if copy.exists():
                _patiently(lambda name=name, copy=copy: copy.replace(data_dir / name))
            elif name not in marker["present"]:
                (data_dir / name).unlink(missing_ok=True)
        # Read once more after new work of the user, it could delete a file.
        _patiently(lambda: (following / _MARKER).unlink(missing_ok=True))
    except OSError as exc:
        raise MixedDataError(type(exc).__name__) from exc


def _finish(area: Path) -> None:
    """Everything is in its place, so only the copies are left to be sorted."""
    try:
        _sort(area)
    except (OSError, ValueError) as exc:
        # The next start tries again, and until then `next` serves as the last restore.
        log.warning("Could not sort the copies of a restore (%s)", type(exc).__name__)


def _sort(area: Path) -> None:
    following, last = area / "next", area / "last"
    result = _read_marker(following / _RESULT)
    if result is None or "mode" not in result:
        # The disk has damaged it. The new files are in their place, and nobody can undo it.
        _delete(following)
        return
    if result["mode"] == "undo":
        _drop_copies(following)
    _delete(following / "new")
    _patiently(lambda: (following / _BACKUP).unlink(missing_ok=True))
    _delete(last)
    # The marker goes along. Without it a start would take the copies for leftovers.
    _patiently(lambda: following.rename(last))


def _fail(data_dir: Path, reason: Failure, exchanging: dict[str, Any] | None = None) -> None:
    """Keep the reason first, so the user hears it whatever ends the way back."""
    area = data_dir / _FOLDER
    kept = _keep_reason(area, reason)
    if exchanging is not None:
        _go_back(data_dir, area / "next", exchanging)
    _delete(area / "next")
    if not kept:
        # The disk was full, and now it has room again.
        _keep_reason(area, reason)


def _keep_reason(area: Path, reason: Failure) -> bool:
    try:
        _write(area / _FAILURE, {"reason": reason})
    except OSError as exc:
        log.warning("Could not keep the result of a restore (%s)", type(exc).__name__)
        return False
    return True


# The new files


def _build(data_dir: Path, new: Path, copy: Backup, marker: dict[str, Any]) -> Added:
    merges = marker["mode"] == "merge"
    present = backup.read_history(data_dir / HISTORY)
    present_saved = backup.read_saved(data_dir / HISTORY)

    saved = {entry.key: entry for entry in copy.saved}
    known_saved = 0
    if merges:
        keys = {entry.key for entry in present_saved}
        known_saved = len(keys & saved.keys())
        saved |= {entry.key: entry for entry in present_saved}
    if merges:
        limit = marker["history_limit"]
    else:
        limit = Settings.model_validate(copy.settings).history_limit
    history, brought_history, known_history, dropped = tuple(present), 0, 0, 0
    if copy.history is not None:
        here = {(entry.created_at, entry.key) for entry in present} if merges else set()
        history = merged_history(present if merges else (), copy.history)
        dropped = max(0, len(history) - limit)
        history = history[dropped:]
        brought = {(entry.created_at, entry.key) for entry in copy.history}
        known_history = len(brought & here)
        brought_history = sum((entry.created_at, entry.key) in brought - here for entry in history)
    create_database(
        new / HISTORY, history, sorted(saved.values(), key=lambda entry: entry.created_at)
    )

    if merges:
        _copy(data_dir / GLOSSARIES, new / GLOSSARIES)
        brought = _merge_glossaries(new / GLOSSARIES, copy.glossaries)
    else:
        numbers = _add_glossaries(new / GLOSSARIES, copy.glossaries)
        brought = len(numbers)
        settings = dict(copy.settings)
        if copy.history is None:
            # The history stays, so a smaller limit must not cut it.
            settings.pop("history_limit", None)
            present_settings = backup.read_settings(data_dir)
            if "history_limit" in present_settings:
                settings["history_limit"] = present_settings["history_limit"]
        chosen = settings.get("chosen_glossaries")
        if isinstance(chosen, list):
            settings["chosen_glossaries"] = [
                numbers[item] for item in chosen if isinstance(item, int) and item in numbers
            ]
        _write(new / SETTINGS, settings | _local_settings(data_dir))
    return Added(
        glossaries=brought,
        saved=len(copy.saved) - known_saved,
        history=brought_history,
        known_glossaries=len(copy.glossaries) - brought,
        known_saved=known_saved,
        known_history=known_history,
        dropped=dropped,
    )


def _local_settings(data_dir: Path) -> dict[str, object]:
    present = backup.read_settings(data_dir)
    return {name: present[name] for name in LOCAL_PREFERENCES & present.keys()}


def _add_glossaries(path: Path, glossaries: Sequence[BackupGlossary]) -> dict[int | None, int]:
    """Return the new number of each one."""
    store = GlossaryStore(path)
    numbers = {}
    for item in glossaries:
        added = store.save(replace(item.glossary, id=None), item.entries)
        assert added.id is not None
        numbers[item.glossary.id] = added.id
    return numbers


def _merge_glossaries(path: Path, glossaries: Sequence[BackupGlossary]) -> int:
    present = backup.read_glossaries(path)
    # The same terms can stand under a name that an earlier merge has given.
    known = {(item.glossary.languages, _terms(item.entries)) for item in present}
    names = {item.glossary.name for item in present}
    added = []
    for item in glossaries:
        if (item.glossary.languages, _terms(item.entries)) in known:
            continue
        name, number = item.glossary.name, 1
        while name in names:
            number += 1
            name = f"{item.glossary.name} ({number})"
        names.add(name)
        added.append(replace(item, glossary=replace(item.glossary, name=name)))
    _add_glossaries(path, added)
    return len(added)


def _terms(entries: Sequence[GlossaryEntry]) -> frozenset[GlossaryEntry]:
    return frozenset(entries)


def _build_undo(data_dir: Path, new: Path) -> Added:
    last = _last(data_dir)
    old = last / "old"
    result = json.loads((last / _RESULT).read_text(encoding="utf-8"))
    if not _is_complete(last, result):
        raise FileNotFoundError(errno.ENOENT, "Incomplete copies")
    after = result["after"]
    if SETTINGS in result["files"]:
        settings = backup.read_settings(old)
        for name in LOCAL_PREFERENCES:
            settings.pop(name, None)
        _write(new / SETTINGS, settings | _local_settings(data_dir))
    if not _copy(old / GLOSSARIES, new / GLOSSARIES):
        GlossaryStore(new / GLOSSARIES)
    present = backup.read_history(data_dir / HISTORY)
    newer = [entry for entry in present if entry.id > after["last_history"]]
    create_database(
        new / HISTORY,
        (*backup.read_history(old / HISTORY), *newer),
        backup.read_saved(old / HISTORY),
    )
    return Added(history=len(newer))


def _fingerprint(folder: Path, files: Sequence[str]) -> dict[str, Any]:
    """Enough to count later changes, without any text."""
    history = backup.read_history(folder / HISTORY)
    settings = backup.read_settings(folder) if SETTINGS in files else {}
    return {
        "last_history": max((entry.id for entry in history), default=0),
        "saved": [entry.key.hex() for entry in backup.read_saved(folder / HISTORY)],
        "glossaries": {
            str(item.glossary.id): hashlib.sha256(repr(item).encode()).hexdigest()
            for item in backup.read_glossaries(folder / GLOSSARIES)
        },
        "settings": {name: settings[name] for name in settings.keys() - _PASSING},
    }


# Files


def _marker(state: str, **values: object) -> dict[str, Any]:
    return {"state": state, **values}


def _read(path: Path) -> dict[str, Any] | None:
    try:
        return _read_marker(path)
    except OSError:
        return None


def _read_marker(path: Path) -> dict[str, Any] | None:
    """Only a missing or damaged file is nothing. One that is held for a moment is not."""
    try:
        data = json.loads(_patiently(lambda: path.read_text(encoding="utf-8")))
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict[str, Any]) -> None:
    """The file has either the old or the new content, also after a power cut."""
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    _patiently(lambda: temporary.replace(path))


def _copy(source: Path, destination: Path) -> bool:
    if not source.exists():
        return False
    if source.suffix == ".sqlite3":
        # This also takes back a change that a crash has left half finished.
        with closing(sqlite3.connect(source)) as one, closing(sqlite3.connect(destination)) as two:
            one.backup(two)
    else:
        shutil.copyfile(source, destination)
    _flush(destination)
    return True


def _flush(path: Path) -> None:
    def flush() -> None:
        with path.open("r+b") as stream:
            os.fsync(stream.fileno())

    _patiently(flush)


def _delete(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


def _patiently[T](action: Callable[[], T], patience: float | None = None) -> T:
    deadline = monotonic() + (_PATIENCE if patience is None else patience)
    while True:
        try:
            return action()
        except PermissionError:
            if monotonic() >= deadline:
                raise
            sleep(0.05)
