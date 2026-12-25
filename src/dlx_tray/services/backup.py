"""One file with the glossaries, saved translations, settings and history (ADR-087).

The file holds texts of the user and is not encrypted. Keys and tokens are never read for it.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from pydantic import TypeAdapter

from dlx_tray.config import NewerSettingsError, portable_preferences
from dlx_tray.core.models import GlossaryEntry, Language, TranslationAnnotations
from dlx_tray.services.glossary import Glossary, GlossaryStore, validate_entries
from dlx_tray.services.history import HistoryEntry, HistoryStore, SavedStore

SUFFIX = ".dlxbackup"
SETTINGS = "settings.json"
GLOSSARIES = "glossaries.sqlite3"
HISTORY = "history.sqlite3"
_FORMAT = 1
_MANIFEST = "manifest.json"
_PARTS = ("settings.json", "glossaries.json", "saved.jsonl", "history.jsonl")
_LARGEST_MANIFEST = 1 << 20
# A small damaged file could otherwise fill the memory.
_LARGEST = 1 << 29
# Read as a whole, which takes about 26 times as much.
_LARGEST_LINE = 1 << 26
_LARGEST_PARTS = {"settings.json": 1 << 20, "glossaries.json": 1 << 26}
_ANNOTATIONS = TypeAdapter(TranslationAnnotations)

# Called now and then with the finished share. It can raise `BackupCancelledError`.
type Progress = Callable[[float], None]


class BackupCancelledError(Exception):
    """The user has stopped the work."""


class DamagedBackupError(ValueError):
    """The file is not a backup, or not all of it is there."""


class LargeBackupError(Exception):
    """There is more data than a backup may hold."""


class NewerBackupError(DamagedBackupError):
    """A later version of the app has made the file."""


@dataclass(frozen=True, slots=True)
class BackupGlossary:
    """The number is the one on the first computer, to which the settings refer."""

    glossary: Glossary
    entries: tuple[GlossaryEntry, ...]


@dataclass(frozen=True, slots=True)
class Counts:
    glossaries: int
    saved: int
    # Nothing if the history is not in the file.
    history: int | None


@dataclass(frozen=True, slots=True)
class Backup:
    created: datetime
    version: str
    settings: dict[str, object]
    glossaries: tuple[BackupGlossary, ...]
    # Both have the oldest entry first.
    saved: tuple[HistoryEntry, ...]
    history: tuple[HistoryEntry, ...] | None = None

    @property
    def counts(self) -> Counts:
        history = None if self.history is None else len(self.history)
        return Counts(len(self.glossaries), len(self.saved), history)


def no_progress(_share: float) -> None:
    pass


# The data of this computer


def read_settings(data_dir: Path) -> dict[str, object]:
    """The saved settings, without the ones that the environment replaces for now."""
    try:
        data = json.loads((data_dir / SETTINGS).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("settings.json must contain a JSON object")
    return data


def read_glossaries(path: Path) -> tuple[BackupGlossary, ...]:
    if not path.exists():
        return ()
    store = GlossaryStore(path)
    return tuple(
        BackupGlossary(item, store.entries(item.id)) for item in store.list() if item.id is not None
    )


def read_history(path: Path) -> tuple[HistoryEntry, ...]:
    return tuple(reversed(HistoryStore(path, 1).list())) if path.exists() else ()


def read_saved(path: Path) -> tuple[HistoryEntry, ...]:
    return tuple(reversed(SavedStore(path).search(""))) if path.exists() else ()


def _numbered(entries: tuple[HistoryEntry, ...]) -> tuple[HistoryEntry, ...]:
    """The file keeps the order and not the numbers of this computer."""
    return tuple(replace(entry, id=number) for number, entry in enumerate(entries, 1))


def count_data(data_dir: Path) -> Counts:
    """What a backup with the history would hold now."""
    history = data_dir / HISTORY
    glossaries = data_dir / GLOSSARIES
    return Counts(
        len(GlossaryStore(glossaries).list()) if glossaries.exists() else 0,
        len(SavedStore(history).keys()) if history.exists() else 0,
        len(read_history(history)),
    )


# Writing


def create(
    data_dir: Path,
    destination: Path,
    *,
    version: str,
    with_history: bool,
    progress: Progress = no_progress,
) -> Counts:
    """Write the file, read it again and only then give it its name."""
    backup = Backup(
        datetime.now(UTC),
        version,
        portable_preferences(read_settings(data_dir)),
        read_glossaries(data_dir / GLOSSARIES),
        _numbered(read_saved(data_dir / HISTORY)),
        _numbered(read_history(data_dir / HISTORY)) if with_history else None,
    )
    progress(0.1)
    with NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            _write(backup, stream, lambda share: progress(0.1 + 0.5 * share))
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if read(temporary, lambda share: progress(0.6 + 0.4 * share)) != backup:
                raise DamagedBackupError
            temporary.replace(destination)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    return backup.counts


def _write(backup: Backup, stream: Any, progress: Progress) -> None:
    glossaries = [
        {
            "id": item.glossary.id,
            "name": item.glossary.name,
            "source_lang": item.glossary.source.value,
            "target_lang": item.glossary.target.value,
            "description": item.glossary.description,
            "entries": [
                {
                    "source_term": entry.source_term,
                    "target_term": entry.target_term,
                    "priority": entry.priority,
                    "pos": entry.pos,
                    "notes": entry.notes,
                }
                for entry in item.entries
            ],
        }
        for item in backup.glossaries
    ]
    parts: list[tuple[str, int, Iterable[bytes]]] = [
        ("settings.json", len(backup.settings), [_json(backup.settings)]),
        ("glossaries.json", len(glossaries), [_json(glossaries)]),
        ("saved.jsonl", len(backup.saved), map(_line, backup.saved)),
    ]
    if backup.history is not None:
        parts.append(("history.jsonl", len(backup.history), map(_line, backup.history)))
    about: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, (name, count, chunks) in enumerate(parts):
            digest, size = hashlib.sha256(), 0
            with archive.open(name, "w", force_zip64=True) as part:
                for index, chunk in enumerate(chunks):
                    if index % 100 == 0:
                        progress((number + index / max(1, count)) / len(parts))
                    part.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            if size > _LARGEST_PARTS.get(name, _LARGEST):
                raise LargeBackupError
            about[name] = {"count": count, "size": size, "sha256": digest.hexdigest()}
        if sum(part["size"] for part in about.values()) > _LARGEST:
            raise LargeBackupError
        manifest = {
            "format": _FORMAT,
            "app_version": backup.version,
            "created": backup.created.isoformat(),
            "parts": about,
        }
        archive.writestr(_MANIFEST, json.dumps(manifest, indent=2))


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _line(entry: HistoryEntry) -> bytes:
    annotations = entry.annotations
    return (
        _json(
            {
                "created_at": entry.created_at.isoformat(),
                "source_lang": entry.source_lang.value,
                "target_lang": entry.target_lang.value,
                "source_text": entry.source_text,
                "target_text": entry.target_text,
                "file_name": entry.file_name,
                "provider": entry.provider,
                "annotations": None
                if annotations is None
                else _ANNOTATIONS.dump_python(annotations, mode="json"),
            }
        )
        + b"\n"
    )


# Reading


def read(path: Path, progress: Progress = no_progress) -> Backup:
    """Check every part of a backup. Nothing in it is trusted before."""
    try:
        with zipfile.ZipFile(path) as archive:
            return _read(archive, progress)
    except (BackupCancelledError, DamagedBackupError):
        raise
    except OSError as exc:
        if exc.errno == errno.EINVAL:
            # A wrong place in the file.
            raise DamagedBackupError from None
        raise
    except NewerSettingsError as exc:
        raise NewerBackupError from exc
    except (
        zipfile.BadZipFile,
        zlib.error,
        ValueError,
        OverflowError,
        KeyError,
        TypeError,
        AttributeError,
        EOFError,
        RecursionError,
        # Encrypted, or packed in a way that Python does not know.
        RuntimeError,
    ) as exc:
        # Without the message, which could repeat a text of the file.
        raise DamagedBackupError(type(exc).__name__) from None


def _read(archive: zipfile.ZipFile, progress: Progress) -> Backup:
    manifest = json.loads(_member(archive, _MANIFEST, _LARGEST_MANIFEST))
    number = manifest["format"]
    if type(number) is not int or number < 1:
        raise DamagedBackupError
    if number > _FORMAT:
        raise NewerBackupError
    parts = manifest["parts"]
    # A part that this version does not know would get lost without a word.
    if not set(_PARTS[:3]) <= parts.keys() <= set(_PARTS):
        raise DamagedBackupError
    sizes = {name: _whole(about["size"]) for name, about in parts.items()}
    if sum(sizes.values()) > _LARGEST or any(
        size > _LARGEST_PARTS.get(name, _LARGEST) for name, size in sizes.items()
    ):
        raise DamagedBackupError
    contents: dict[str, bytes] = {}
    for name, about in parts.items():
        content = _member(archive, name, sizes[name])
        if len(content) != sizes[name] or hashlib.sha256(content).hexdigest() != about["sha256"]:
            raise DamagedBackupError
        contents[name] = content
        progress(0.3 * len(contents) / len(parts))

    settings = json.loads(contents["settings.json"])
    glossaries = tuple(map(_glossary, json.loads(contents["glossaries.json"])))
    saved = tuple(_entries(contents["saved.jsonl"], lambda share: progress(0.3 + 0.2 * share)))
    lines = contents.get("history.jsonl")
    history = (
        None if lines is None else tuple(_entries(lines, lambda share: progress(0.5 + 0.5 * share)))
    )
    found = len(settings), len(glossaries), len(saved), len(history or ())
    if any(
        parts[name]["count"] != count
        for name, count in zip(_PARTS, found, strict=True)
        if name in parts
    ):
        raise DamagedBackupError
    if len({entry.key for entry in saved}) != len(saved):
        raise DamagedBackupError
    version = manifest["app_version"]
    if not isinstance(version, str):
        raise DamagedBackupError
    return Backup(
        _time(manifest["created"]),
        version[:40],
        portable_preferences(settings),
        glossaries,
        saved,
        history,
    )


def _member(archive: zipfile.ZipFile, name: str, largest: int) -> bytes:
    with archive.open(name) as part:
        content = part.read(largest + 1)
    if len(content) > largest:
        raise DamagedBackupError
    return content


def _integer(value: object) -> int:
    if type(value) is not int:
        raise DamagedBackupError
    return value


def _whole(value: object) -> int:
    if _integer(value) < 0:
        raise DamagedBackupError
    return _integer(value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise DamagedBackupError
    # A lone half of a character cannot be stored.
    value.encode("utf-8")
    return value


def _optional(value: object) -> str | None:
    return None if value is None else _text(value)


def _time(value: object) -> datetime:
    time = datetime.fromisoformat(_text(value))
    # Windows cannot show other years.
    if time.tzinfo is None or not 1971 <= time.year < 3000:
        raise DamagedBackupError
    return time.astimezone(UTC)


def _glossary(data: dict[str, Any]) -> BackupGlossary:
    name = _text(data["name"]).strip()
    description = _text(data["description"])
    source, target = Language(data["source_lang"]), Language(data["target_lang"])
    if not name or "\0" in name + description:
        raise DamagedBackupError
    if not source.can_be_source or not target.can_be_target:
        raise DamagedBackupError
    entries = validate_entries(
        GlossaryEntry(
            _text(item["source_term"]),
            _text(item["target_term"]),
            _integer(item["priority"]),
            _optional(item["pos"]),
            _optional(item["notes"]),
        )
        for item in data["entries"]
    )
    return BackupGlossary(Glossary(name, source, target, description, _whole(data["id"])), entries)


def _entries(content: bytes, progress: Progress) -> Iterator[HistoryEntry]:
    done = 0
    for number, line in enumerate(BytesIO(content), 1):
        if len(line) > _LARGEST_LINE:
            raise DamagedBackupError
        done += len(line)
        if number % 100 == 1:
            progress(done / len(content))
        data = json.loads(line)
        annotations = data["annotations"]
        yield HistoryEntry(
            id=number,
            created_at=_time(data["created_at"]),
            source_lang=Language(data["source_lang"]),
            target_lang=Language(data["target_lang"]),
            source_text=_text(data["source_text"]),
            target_text=_text(data["target_text"]),
            file_name=_optional(data["file_name"]),
            provider=_text(data["provider"]),
            annotations=None if annotations is None else _ANNOTATIONS.validate_python(annotations),
        )
