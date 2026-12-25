"""Keep finished translations of files until somebody has saved them (ADR-085).

The app can end at any moment: Windows shuts down, Setup closes it, or the power fails. The files
hold texts of the user, so neither they nor their names may reach the log.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from uuid import uuid4

from dlx_tray.fileio.translation import FILE_SUFFIXES, SourceOverwriteError

log = logging.getLogger(__name__)

_KEY = re.compile(r"[0-9a-f]{32}")
_ABOUT = "about.json"
_LONGEST_NAME = 255
# A virus scanner can hold a new file for a moment, and Windows then refuses to move its folder.
_PATIENCE = 3.0


def new_key() -> str:
    return uuid4().hex


@dataclass(frozen=True, slots=True)
class UnsavedFile:
    key: str
    # The name that was suggested for the translation.
    name: str
    # The original, which a saved translation must not replace.
    source: Path
    created: datetime
    content: Path


class RecoveryStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def write(
        self, key: str, name: str, source: Path, export: Callable[[Path], object]
    ) -> UnsavedFile:
        """Let `export` write the file, and show it to `list` only when all of it is there."""
        temporary = self._folder / f"{key}.tmp"
        temporary.mkdir(parents=True)
        try:
            content = temporary / f"file{Path(name).suffix.lower()}"
            export(content)
            _flush(content)
            created = datetime.now(UTC)
            about = {"name": name, "source": str(source), "created": created.isoformat()}
            (temporary / _ABOUT).write_text(json.dumps(about), encoding="utf-8")
            _flush(temporary / _ABOUT)
            final = _move(temporary, self._folder / key)
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return UnsavedFile(key, name, source, created, final / content.name)

    def clean(self) -> None:
        """Remove what the app was writing or deleting when it ended. Only for its start."""
        for folder in self._folder.glob("*.tmp"):
            shutil.rmtree(folder, ignore_errors=True)

    def list(self) -> tuple[UnsavedFile, ...]:
        """Return the kept files, the newest first. Damaged ones stay where they are."""
        found = []
        for folder in self._folder.iterdir() if self._folder.is_dir() else ():
            if _KEY.fullmatch(folder.name):
                try:
                    found.append(self._read(folder))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    log.warning("Could not read an unsaved translation (%s)", type(exc).__name__)
        return tuple(sorted(found, key=lambda item: item.created, reverse=True))

    @staticmethod
    def _read(folder: Path) -> UnsavedFile:
        about = json.loads((folder / _ABOUT).read_text(encoding="utf-8"))
        # The name comes from a file, so it must not lead into another folder.
        name = Path(str(about["name"])).name
        suffix = Path(name).suffix.lower()
        content = folder / f"file{suffix}"
        if suffix not in FILE_SUFFIXES or not content.is_file():
            raise ValueError("Incomplete unsaved translation")
        created = datetime.fromisoformat(about["created"])
        if created.tzinfo is None:
            raise ValueError("Invalid time of an unsaved translation")
        return UnsavedFile(folder.name, name, Path(str(about["source"])), created, content)

    def remove(self, key: str) -> None:
        folder = self._folder / key
        if _KEY.fullmatch(key) and folder.is_dir():
            # First out of the list, in case that a program still reads the file.
            shutil.rmtree(_move(folder, folder.with_suffix(".tmp")), ignore_errors=True)


def _flush(path: Path) -> None:
    """Without this a power cut can leave an empty file under its final name."""

    def flush() -> None:
        with path.open("r+b") as stream:
            os.fsync(stream.fileno())

    _patiently(flush)


def _move(folder: Path, target: Path) -> Path:
    return _patiently(lambda: folder.rename(target))


def _patiently[T](action: Callable[[], T]) -> T:
    deadline = monotonic() + _PATIENCE
    while True:
        try:
            return action()
        except PermissionError:
            if monotonic() >= deadline:
                raise
            sleep(0.05)


def save_copy(file: UnsavedFile, destination: Path) -> None:
    """Write a kept file to the place that the user has chosen, which may exist."""
    if _is_same(destination, file.source):
        raise SourceOverwriteError
    temporary = _copy_beside(file.content, destination)
    try:
        temporary.replace(destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def save_beside_others(file: UnsavedFile, folder: Path) -> Path:
    """Write a kept file into a folder under a name that is still free."""
    return write_beside_others(folder, file.name, lambda path: shutil.copyfile(file.content, path))


def write_beside_others(folder: Path, name: str, export: Callable[[Path], object]) -> Path:
    """Let `export` write a file into a folder, and give it a name that is still free."""
    first = folder / name
    # The export looks at the extension.
    temporary = folder / f"~{uuid4().hex}{first.suffix}"
    try:
        export(temporary)
        for number in count(1):
            ending = f" ({number}){first.suffix}" if number > 1 else first.suffix
            free = first.stem[: _LONGEST_NAME - len(ending)] + ending
            try:
                # On Windows this fails for a name that exists, so no other program can lose a file.
                return temporary.rename(folder / free)
            except FileExistsError:
                continue
        raise AssertionError
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _is_same(one: Path, other: Path) -> bool:
    try:
        return one.samefile(other)
    except OSError:
        return one.absolute() == other.absolute()


def _copy_beside(content: Path, destination: Path) -> Path:
    with (
        content.open("rb") as source,
        NamedTemporaryFile(dir=destination.parent, delete=False) as stream,
    ):
        temporary = Path(stream.name)
        try:
            shutil.copyfileobj(source, stream)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    return temporary
