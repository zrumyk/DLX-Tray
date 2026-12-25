"""Load a file snapshot and export its translated text segments."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from docx import Document

from dlx_tray.core.chunker import paragraphs
from dlx_tray.core.models import PhilologicalNote

from .docx_io import (
    _save_docx,
    _translate_document,
    replace_pictures,
    validate_docx_package,
)
from .pdf_io import NoTextLayerError, read_pdf_paragraphs, write_pdf_translation
from .txt import check_input_file_size, read_txt, write_txt

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .office import OfficePackage
    from .pdf_io import PdfParagraph
    from .pdf_pictures import PdfPackage, PlacedPicture
    from .pictures import DocumentPicture
    from .pieces import Piece
    from .pptx_io import Presentation
    from .xlsx_io import Workbook

log = logging.getLogger(__name__)

FILE_SUFFIXES = (".txt", ".docx", ".pdf", ".srt", ".md", ".markdown", ".pptx", ".xlsx")


class EmptyFileError(ValueError):
    """The file has no translatable text."""


class SourceOverwriteError(ValueError):
    """The destination refers to the input file."""


@dataclass(frozen=True, slots=True)
class SourceFile:
    path: Path
    segments: tuple[str, ...]
    docx_package: bytes | None = None
    txt_prefix: str = ""
    txt_separators: tuple[str, ...] | None = None
    # How the parts of a document with markup are written.
    pieces: tuple[Piece, ...] = ()
    office: Presentation | Workbook | None = None
    # What stays in the original language: the kind of each part and how many there are.
    left: tuple[tuple[str, int], ...] = ()
    # What can be read and drawn anew, and the pictures that nobody can change, by the reason.
    pictures: tuple[DocumentPicture, ...] = ()
    pictures_left: tuple[tuple[str, int], ...] = ()

    # Only for a PDF: where its paragraphs and its pictures stand.
    pdf: PdfPackage | None = None
    paragraphs: tuple[PdfParagraph, ...] = ()
    picture_places: tuple[PlacedPicture, ...] = ()

    @property
    def picture_count(self) -> int:
        return len(self.pictures) + sum(count for _kind, count in self.pictures_left)

    @property
    def output_suffixes(self) -> tuple[str, ...]:
        return self.suffixes(with_pictures=False)

    def suffixes(self, *, with_pictures: bool) -> tuple[str, ...]:
        """The formats of the translation. The first one has the most of it."""
        suffix = self.path.suffix.lower()
        if suffix == ".pdf":
            # A PDF cannot get another text, so it is only worth it for its pictures.
            if not self.segments:
                return (".pdf",)
            return (".docx", ".pdf", ".txt") if with_pictures else (".docx", ".txt")
        # The text of a workbook would lose the look of its numbers and dates, and a file with
        # nothing but pictures has no text of its own.
        only_itself = suffix in (".txt", ".xlsx") or not self.segments
        return (suffix,) if only_itself else (suffix, ".txt")

    @classmethod
    def read(cls, path: Path) -> SourceFile:
        match path.suffix.lower():
            case ".txt":
                content = read_txt(path)
                body = content.lstrip()
                text = body.rstrip()
                if not text:
                    raise EmptyFileError
                pieces = paragraphs(text)
                return cls(
                    path,
                    tuple(piece.text for piece in pieces),
                    txt_prefix=content[: len(content) - len(body)],
                    txt_separators=(*(piece.separator for piece in pieces[:-1]), body[len(text) :]),
                )
            case ".srt" | ".md" | ".markdown" as suffix:
                # These readers would only make the start of the app longer.
                from .markdown import parse_markdown
                from .srt import parse_srt

                pieces = (parse_srt if suffix == ".srt" else parse_markdown)(read_txt(path))
                if not pieces.items:
                    raise EmptyFileError
                return cls(
                    path,
                    tuple(piece.text for piece in pieces.items),
                    txt_prefix=pieces.kept[0],
                    txt_separators=tuple(pieces.kept[1:]),
                    pieces=tuple(pieces.items),
                )
            case ".pptx" | ".xlsx" as suffix:
                check_input_file_size(path)
                from .pptx_io import Presentation
                from .xlsx_io import Workbook

                office = (Presentation if suffix == ".pptx" else Workbook)(path.read_bytes())
                pictures, pictures_left = _pictures(office.package)
                if not office.segments and not pictures:
                    raise EmptyFileError
                return cls(
                    path,
                    office.segments,
                    office=office,
                    left=office.left,
                    pictures=pictures,
                    pictures_left=pictures_left,
                )
            case ".pdf":
                return cls._read_pdf(path)
            case ".docx":
                check_input_file_size(path)
                package = path.read_bytes()
                validate_docx_package(package)
                segments: list[str] = []

                def collect(text: str) -> str:
                    segments.append(text)
                    return text

                left = _translate_document(Document(BytesIO(package)), collect)
                from .office import OfficePackage

                pictures, pictures_left = _pictures(OfficePackage(package))
                if not segments and not pictures:
                    raise EmptyFileError
                return cls(
                    path,
                    tuple(segments),
                    package,
                    left=tuple((kind, count) for kind, count in left.items() if count),
                    pictures=pictures,
                    pictures_left=pictures_left,
                )
            case _:
                raise ValueError("Unsupported input file format.")

    @property
    def compares_words(self) -> bool:
        """Whether formulas look for words, which the translation can change in the cells."""
        return self.office is not None and self.office.compares_words

    def render(self, index: int, translation: str) -> str:
        """Write a part with the markup of its document. The original text stays as it was."""
        return self.pieces[index].render(translation) if self.pieces else translation

    def assemble(self, segments: Sequence[str], *, partial: str = "") -> str:
        """Render the source, translated file, or translated prefix in document order."""
        if self.txt_separators is None:
            return "\n\n".join([*segments, partial] if partial else segments)
        if not segments and not partial:
            return ""
        completed = "".join(
            self.render(index, text) + separator
            for index, (text, separator) in enumerate(
                zip(segments, self.txt_separators, strict=False)
            )
        )
        return self.txt_prefix + completed + partial

    def ai_segments(self, budget: int) -> tuple[tuple[str, ...], frozenset[int]]:
        if self.docx_package is None:
            return self.segments, frozenset()
        segments: list[str] = []
        linked: set[int] = set()

        def collect(text: str) -> str:
            segments.append(text)
            return text

        def collect_linked(text: str) -> str:
            linked.add(len(segments))
            return collect(text)

        _translate_document(
            Document(BytesIO(self.docx_package)),
            collect,
            hyperlink_budget=budget,
            translate_linked=collect_linked,
        )
        return tuple(segments), frozenset(linked)

    def save(
        self,
        destination: Path,
        translations: tuple[str, ...],
        *,
        segment_notes: Sequence[tuple[PhilologicalNote, ...]] = (),
        include_notes_comments: bool = False,
        hyperlink_budget: int = 0,
        pictures: Mapping[str, bytes] | None = None,
    ) -> None:
        """Write the translation. New pictures take the places of the ones with their names."""
        suffix = destination.suffix.lower()
        if suffix not in self.suffixes(with_pictures=pictures is not None) or (
            not (self.docx_package and hyperlink_budget) and len(translations) != len(self.segments)
        ):
            raise ValueError("Invalid file translation export.")
        try:
            same_file = destination.samefile(self.path)
        except FileNotFoundError:
            same_file = False
        if same_file or destination.resolve() == self.path.resolve():
            raise SourceOverwriteError

        if self.office is not None:
            self.office.save(destination, translations, pictures)
        elif self.docx_package is not None:
            document = Document(BytesIO(self.docx_package))
            replacements = iter(translations)

            def replace_segment(_source: str) -> str:
                replacement = next(replacements, None)
                if replacement is None:
                    raise ValueError("Invalid file translation export.")
                return replacement

            _translate_document(
                document,
                replace_segment,
                segment_notes if include_notes_comments else (),
                hyperlink_budget=hyperlink_budget,
            )
            if next(replacements, None) is not None:
                raise ValueError("Invalid file translation export.")
            if suffix == ".txt":
                from .plain import document_text

                write_txt(destination, document_text(document))
            else:
                replace_pictures(document, pictures or {})
                _save_docx(document, destination)
        elif self.pdf is not None and suffix == ".pdf":
            self.pdf.write(destination, pictures or {})
        elif self.path.suffix.lower() == ".pdf":
            write_pdf_translation(
                destination,
                translations,
                pictures=self._pictures_between(pictures) if pictures is not None else None,
                segment_notes=segment_notes,
                include_notes_comments=include_notes_comments,
            )
        else:
            write_txt(destination, self._text(translations, suffix))

    @classmethod
    def _read_pdf(cls, path: Path) -> SourceFile:
        from .pdf_pictures import PdfPackage, PdfPictures

        check_input_file_size(path)
        data = path.read_bytes()
        package = PdfPackage(data)
        try:
            found = package.find()
        except Exception as exc:
            # The text can be translated without them.
            log.warning("Could not look for the pictures of a PDF (%s)", type(exc).__name__)
            found = PdfPictures()
        try:
            paragraphs = tuple(read_pdf_paragraphs(data))
        except NoTextLayerError:
            if not found.pictures:
                raise
            paragraphs = ()
        return cls(
            path,
            tuple(paragraph.text for paragraph in paragraphs),
            pictures=tuple(found.pictures),
            pictures_left=tuple(found.left.items()),
            pdf=package,
            paragraphs=paragraphs,
            picture_places=tuple(found.places),
        )

    @property
    def places_pictures(self) -> bool:
        """Whether the Word document of a PDF gets pictures, and not only the text of its scans."""
        return bool(self._order_of_pictures())

    def _order_of_pictures(self) -> dict[int, list[tuple[str, float]]]:
        if self.pdf is None:
            return {}
        from .pdf_pictures import pictures_between

        return pictures_between(self.paragraphs, self.picture_places)

    def _pictures_between(
        self, pictures: Mapping[str, bytes]
    ) -> dict[int, list[tuple[bytes, float]]]:
        """All pictures of a PDF for its Word document, the translated and the other ones."""
        assert self.pdf is not None
        result: dict[int, list[tuple[bytes, float]]] = {}
        for number, items in self._order_of_pictures().items():
            for name, width in items:
                try:
                    data = pictures.get(name) or self.pdf.read_small(name)
                except Exception as exc:
                    # The text of the document is worth more than one of its pictures.
                    log.warning("Could not read a picture of a document (%s)", type(exc).__name__)
                    continue
                result.setdefault(number, []).append((data, width))
        return result

    def _text(self, translations: tuple[str, ...], suffix: str) -> str:
        if suffix == self.path.suffix.lower():
            return self.assemble(translations)
        from .plain import markdown_text, subtitles_text

        # The segments themselves give the original document again.
        original = self.assemble(self.segments)
        write = subtitles_text if self.path.suffix.lower() == ".srt" else markdown_text
        return write(original, translations)


def _pictures(
    package: OfficePackage,
) -> tuple[tuple[DocumentPicture, ...], tuple[tuple[str, int], ...]]:
    from .pictures import find_pictures

    try:
        found = find_pictures(package)
    except (KeyError, ValueError, OSError, SyntaxError):
        # The text can be translated without them.
        return (), ()
    left = tuple((kind, count) for kind, count in found.left.items() if count)
    return tuple(found.pictures), left
