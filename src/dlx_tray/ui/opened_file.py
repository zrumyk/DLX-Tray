"""What the Files page tells about a file, for one file and for a queue."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QLocale

from dlx_tray.core import chunker
from dlx_tray.fileio.pdf_io import NoTextLayerError
from dlx_tray.fileio.translation import EmptyFileError, SourceFile


@dataclass(frozen=True, slots=True)
class OpenedFile:
    """A thread finds it out."""

    source: SourceFile
    characters: int
    size: int

    @classmethod
    def read(cls, path: Path) -> OpenedFile:
        source = SourceFile.read(path)
        return cls(source, sum(map(chunker.utf16_len, source.segments)), path.stat().st_size)


def file_kind(suffix: str) -> str:
    """The name of the drawing for a file."""
    return "md" if suffix.lower() == ".markdown" else suffix.lower().removeprefix(".")


def describe_size(size: int) -> str:
    translate = QCoreApplication.translate
    if size < 1024 * 1024:
        return translate("FileController", "{size} KB").format(size=max(1, round(size / 1024)))
    return translate("FileController", "{size} MB").format(
        size=QLocale().toString(size / 1024**2, "f", 1)
    )


def open_failure_text(error: type[Exception]) -> str:
    translate = QCoreApplication.translate
    if issubclass(error, NoTextLayerError):
        return translate("FileController", "This PDF has no extractable text layer.")
    if issubclass(error, EmptyFileError):
        return translate("FileController", "The file contains no text to translate.")
    return translate(
        "FileController", "Could not open the file. Check its format and access permissions."
    )
