"""What the Files page tells about a file, for one file and for a queue."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QLocale

from dlx_tray.core import chunker
from dlx_tray.fileio.pdf_io import NoTextLayerError
from dlx_tray.fileio.translation import EmptyFileError, SourceFile

if TYPE_CHECKING:
    from dlx_tray.ui.document_pictures import TranslatedPictures


@dataclass(frozen=True, slots=True)
class OpenedFile:
    """A thread finds it out."""

    source: SourceFile
    # The length of every paragraph that is not empty.
    lengths: tuple[int, ...]
    size: int

    @classmethod
    def read(cls, path: Path) -> OpenedFile:
        source = SourceFile.read(path)
        lengths = tuple(chunker.utf16_len(text) for text in source.segments if text.strip())
        return cls(source, lengths, path.stat().st_size)

    @property
    def characters(self) -> int:
        return sum(map(chunker.utf16_len, self.source.segments))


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


def describe_left(source: SourceFile) -> list[dict[str, object]]:
    """What stays in the original language because the app cannot translate it."""
    translate = QCoreApplication.translate
    texts = {
        "formulas": (
            translate("FileController", "formulas"),
            translate("FileController", "They stay as they were."),
        ),
        "fields": (
            translate("FileController", "fields, such as the contents and references"),
            translate("FileController", "Word writes them anew: Ctrl+A, then F9."),
        ),
        "comments": (
            translate("FileController", "comments"),
            translate("FileController", "They belong to their authors."),
        ),
        "charts": (
            translate("FileController", "charts"),
            translate("FileController", "Change their texts in the program itself."),
        ),
        "diagrams": (
            translate("FileController", "SmartArt"),
            translate("FileController", "Change its texts in the program itself."),
        ),
        "choices": (
            translate("FileController", "lists and placeholders of forms"),
            translate("FileController", "Their texts have to match the choices."),
        ),
        "boxes": (
            translate("FileController", "text boxes"),
            translate("FileController", "The app translates only the cells."),
        ),
        "other": (
            translate("FileController", "other parts"),
            translate(
                "FileController",
                "WordArt, watermarks, embedded documents and small notes over letters.",
            ),
        ),
    }
    return [
        {"count": count, "name": texts[kind][0], "reason": texts[kind][1]}
        for kind, count in source.left
    ]


def describe_pictures_left(
    source: SourceFile, pictures: TranslatedPictures
) -> list[dict[str, object]]:
    """The images that stay as they are, by the reason."""
    translate = QCoreApplication.translate
    texts = {
        "wordless": (
            translate("FileController", "images without words"),
            translate("FileController", "Photos, drawings, and pictures with nothing but numbers."),
        ),
        "logos": (
            translate("FileController", "logos"),
            translate(
                "FileController",
                "A few words beside an emblem, or in a header or footer, are a name.",
            ),
        ),
        "unsure": (
            translate("FileController", "images that are hard to read"),
            translate("FileController", "The app is not sure of their text or its language."),
        ),
        "same": (
            translate("FileController", "images that need no translation"),
            translate(
                "FileController",
                "Their text is in the target language, or its translation is the same.",
            ),
        ),
        "slow": (
            translate("FileController", "images that take too long"),
            translate("FileController", "Translate them one by one on the Images page."),
        ),
        "vectors": (
            translate("FileController", "drawings in EMF, WMF or SVG"),
            translate("FileController", "The app cannot change such drawings."),
        ),
        "animations": (
            translate("FileController", "animations"),
            translate("FileController", "The app cannot change moving images."),
        ),
        "others": (
            translate("FileController", "other images"),
            translate(
                "FileController",
                "They are damaged, too large, or of a kind that the app does not change.",
            ),
        ),
        "skipped": (
            translate("FileController", "images that were skipped"),
            translate(
                "FileController", "Their text was not translated, because its request failed."
            ),
        ),
        "engine": (
            translate("FileController", "images that were not read"),
            translate(
                "FileController", "The text recognition did not start. Install DLX Tray again."
            ),
        ),
    }
    counts = Counter(dict(source.pictures_left))
    counts.update(dict(pictures.left))
    return [
        {"count": counts[kind], "name": name, "reason": reason}
        for kind, (name, reason) in texts.items()
        if counts[kind]
    ]
